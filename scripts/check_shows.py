"""Refresh data/gig.json using PyYAML, beautifulsoup4, Pillow and Tesseract for flyers."""

import gzip
import json
import logging
import re
import subprocess
import sys
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from html import unescape
from io import BytesIO
from pathlib import Path
from time import monotonic, sleep, time
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import yaml
from bs4 import BeautifulSoup
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data/gig.json"
CACHE = ROOT / ".cache/gig-check"
SONGKICK = "https://www.songkick.com"
ARTIST_PATH = re.compile(r"/artists/(\d+-[a-z0-9-]+)")
LOG = logging.getLogger("gigs")
stats = defaultdict(int)
failures = []
# Listings a source returned as scheduled in this run, by URL.
listed = set()
GANCIO = ("all.askapunk.net", "chicago.askapunk.net", "montreal.askapunk.net", "toronto.askapunk.net", "offbeat.amsterdam", "keepkarlsruheboring.org", "gancio.cisti.org")


# Runs every two days. Refetch pages saved by the previous run.
def fetch(url, key, ttl=36, delay=1):
    path = CACHE / key
    if path.exists() and path.stat().st_size and time() - path.stat().st_mtime < ttl * 3600:
        stats["cache"] += 1
        return path.read_bytes()
    host = urlsplit(url).hostname
    blocked = CACHE / ("blocked-" + host)
    if blocked.exists() and time() - blocked.stat().st_mtime < 48 * 3600:
        raise ValueError(blocked.read_text() + " (retry after 48h)")
    sleep(delay)
    stats["requests"] += 1
    request = Request(url, headers={"User-Agent": "ScreamoIndex-Gigs/1.0 (+https://chaosis.us/)"})
    CACHE.mkdir(parents=True, exist_ok=True)
    try:
        with urlopen(request, timeout=25) as response:
            data = response.read()
            if response.status == 202 and not data:
                blocked.write_text(f"HTTP 202, missing data from {host}")
            if not data or response.status != 200:
                raise ValueError(f"HTTP {response.status}, missing data from {host}")
    except HTTPError as exc:
        if exc.code in (403, 429):
            blocked.write_text(f"HTTP {exc.code} from {host}")
        raise
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    return data


def slugify(name):
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub("[^a-z0-9]+", "-", text.lower()).strip("-")


def artist_index(active, names):
    targets = defaultdict(set)
    for name, slugs in names.items():
        key = slugify(name)
        if key:
            targets[key].update(slugs)
    index = fetch(SONGKICK + "/sitemap.xml", "songkick-index")
    parts = re.findall(rb"<loc>https://www.songkick.com/sitemap/(artists\.\d+\.xml\.gz)</loc>", index)
    if not parts:
        raise ValueError("No Songkick artist sitemaps")
    matches = defaultdict(set)
    for i, part in enumerate(parts, 1):
        key = part.decode()
        data = fetch(SONGKICK + "/sitemap/" + key, key)
        xml = gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data
        artists = re.findall(rb"<loc>https://www.songkick.com/artists/(\d+-[^/<]+)</loc>", xml)
        if not artists:
            raise ValueError(f"No artists in {key}")
        for artist in artists:
            artist = artist.decode()
            options = targets.get(artist.split("-", 1)[1], set())
            if len(options) == 1:
                slug = next(iter(options))
                if slug in active:
                    matches[slug].add(artist)
        LOG.info("Songkick index %s/%s: %s artists, %s catalogue matches so far", i, len(parts), len(artists), len(matches))
    return {next(iter(ids)): slug for slug, ids in matches.items() if len(ids) == 1}


def normalize(name):
    return " ".join(name.casefold().split())


def catalogue(origins=None, homes=None):
    names = defaultdict(set)
    active = {}
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    for path in sorted((ROOT / "data/bands").glob("*.yaml")):
        band = yaml.load(path.read_bytes(), Loader=loader)
        slug = band["slug"]
        if band.get("status") == "active":
            active[slug] = normalize(band["name"])
            if homes is not None:
                homes[slug] = (band.get("country_code"), band.get("city"), band.get("country"))
            if origins is not None:
                origins[band.get("country")].add(slug)
        # Include inactive bands when checking for ambiguous names and aliases.
        for name in [band["name"], *(band.get("aka") or [])]:
            if isinstance(name, str) and name.strip():
                names[normalize(name)].add(slug)
    if not active:
        raise ValueError("Missing active band catalogue")
    return active, names


def calendar(artist, html):
    page = BeautifulSoup(html, "html.parser")
    link = page.select_one('link[rel="canonical"]')
    if not link or urlsplit(link["href"]).path != f"/artists/{artist}/calendar":
        raise ValueError(f"Unexpected calendar for {artist}")
    events = []
    for script in page.select('.upcoming script[type="application/ld+json"]'):
        payload = json.loads(script.string)
        for event in payload if isinstance(payload, list) else [payload]:
            if event.get("@type") in {"MusicEvent", "Festival", "Event"}:
                events.append(event)
    if page.select_one(".upcoming .event-listing") and not events:
        raise ValueError(f"Missing event data for {artist}")
    return events


def performers(event):
    for performer in event.get("performer") or []:
        link = urlsplit(performer.get("sameAs") or "")
        match = ARTIST_PATH.fullmatch(link.path)
        if match and link.hostname in {"www.songkick.com", "songkick.com"}:
            yield match.group(1), normalize(performer.get("name", ""))


def event_id(url):
    path = urlsplit(url).path
    match = re.fullmatch(r"/(?:concerts/|festivals/[^/]+/id/)(\d+)(?:-[^/]*)?/?", path)
    return match.group(1) if match else None


def sources(shows):
    for show in shows:
        for src in show["src"]:
            if src["k"] == "songkick" and event_id(src["url"]):
                yield show, src


def confirmed_ids(shows, names, events):
    # Reuse IDs stored with gigs. A search result alone never establishes identity.
    bills = {}
    ids = defaultdict(set)
    for show, src in sources(shows):
        bills[show["date"], event_id(src["url"])] = show["bands"]
        for slug, artist in src.get("artists", {}).items():
            if slug in show["bands"] and ARTIST_PATH.fullmatch("/artists/" + artist):
                ids[slug].add(artist)
    for event in events:
        bill = bills.get((event["startDate"][:10], event_id(event["url"])), ())
        for artist, key in performers(event):
            options = names.get(key, set())
            if len(options) == 1 and options.intersection(bill):
                ids[next(iter(options))].add(artist)

    # Reject conflicting IDs in either direction, including across aliases.
    owners = defaultdict(set)
    for slug, artists in ids.items():
        for artist in artists:
            owners[artist].add(slug)
    return {artist: slug for artist, slugs in owners.items() for slug in slugs
            if len(slugs) == 1 and len(ids[slug]) == 1}


def discover(ids, names, shows, events, searched):
    # A curated festival ID and date plus a unique, distinctive search result
    # can identify a band when Songkick splits the lineup across artist pages.
    bills = {(s["date"], event_id(src["url"])) for s, src in sources(shows)
             if set(s["bands"]).intersection(ids.values())}
    shared = defaultdict(set)
    candidates = defaultdict(set)
    for event in events:
        key = event_id(event["url"])
        if not key or not event.get("eventStatus", "").endswith("EventScheduled"):
            continue
        lineup = list(performers(event))
        known = any(a in ids and ids[a] in names.get(n, ()) for a, n in lineup)
        for artist, name in lineup:
            options = names.get(name, set())
            if len(options) != 1 or artist in ids:
                continue
            slug = next(iter(options))
            if slug in ids.values():
                continue
            if (event["startDate"][:10], key) in bills and searched.get(artist) == slug:
                if len(name.split()) >= 2 and len(name) >= 8:
                    candidates[slug].add(artist)
            if known and urlsplit(event["url"]).path.startswith("/concerts/"):
                shared[artist, slug].add(event["startDate"][:10])
    # Require two different days on a verified band's tour for an unsearched act.
    for (artist, slug), dates in shared.items():
        if len(dates) >= 2:
            candidates[slug].add(artist)
    for slug, artists in candidates.items():
        if len(artists) == 1:
            artist = next(iter(artists))
            if sum(artist in choices for choices in candidates.values()) == 1:
                ids[artist] = slug


def merge(shows, events, ids, names, today):
    existing = {event_id(src["url"]): (show, src) for show, src in sources(shows)}
    for event in events:
        day = date.fromisoformat(event["startDate"][:10])
        if not today <= day <= today + timedelta(days=183):
            continue
        if not event.get("eventStatus", "").endswith("EventScheduled"):
            continue
        key = event_id(event["url"])
        artists = {ids[a]: a for a, name in performers(event)
                   if a in ids and ids[a] in names.get(name, ())}
        if not key or not artists:
            continue
        if key in existing:
            show, src = existing[key]
            if show["date"] != day.isoformat():
                continue
        else:
            place = event.get("location") or {}
            address = place.get("address") or {}
            geo = place.get("geo") or {}
            city, country = address.get("addressLocality"), address.get("addressCountry")
            if not city or not country or not place.get("name"):
                continue
            if country in ("US", "Canada") and address.get("addressRegion"):
                city += ", " + address["addressRegion"]
            city = city_name(country, city)
            same = [s for s in shows if s["date"] == day.isoformat() and s["city"] == city and
                    s["country"] == country and (slugify(s["venue"]) == slugify(place["name"])
                    or artists.keys() & set(s["bands"]))]
            if same:
                if len(same) == 1 and not same[0].get("festival"):
                    same[0]["bands"].extend(sorted(artists.keys() - set(same[0]["bands"])))
                    if same[0]["venue"] == "TBA":
                        same[0]["venue"] = place["name"]
                    same[0]["src"].append(dict(k="songkick", label="Songkick",
                                               url=SONGKICK + urlsplit(event["url"]).path, artists=artists))
                    existing[key] = same[0], same[0]["src"][-1]
                continue
            # One Songkick ID can mix unrelated acts. Require matching bill evidence
            # for a one-word name before creating a new gig.
            if len(artists) == 1 and not any(" " in n for a, n in performers(event) if a in ids):
                continue
            if geo.get("latitude") is None or geo.get("longitude") is None:
                continue
            lat, lon = float(geo["latitude"]), float(geo["longitude"])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            src = {"k": "songkick", "label": "Songkick", "url": SONGKICK + urlsplit(event["url"]).path}
            show = {"date": day.isoformat(), "city": city, "country": country,
                    "lat": round(lat, 3), "lon": round(lon, 3), "venue": place["name"],
                    "bands": [], "src": [src]}
            if event.get("@type") == "Festival" and (event.get("endDate") or "")[:10] > show["date"]:
                show["end_date"] = date.fromisoformat(event["endDate"][:10]).isoformat()
            shows.append(show)
            existing[key] = show, src
        show["bands"].extend(sorted(artists.keys() - set(show["bands"])))
        src.setdefault("artists", {}).update(artists)


CITIES = {
    "offbeat.amsterdam": ("Amsterdam", "Netherlands", "Europe/Amsterdam", 52.37, 4.90),
    "keepkarlsruheboring.org": ("Karlsruhe", "Germany", "Europe/Berlin", 49.01, 8.40),
    "gancio.cisti.org": ("Torino", "Italy", "Europe/Rome", 45.07, 7.69),
    "chicago.askapunk.net": ("Chicago, IL", "US", "America/Chicago", 41.88, -87.63),
    "berlin.askapunk.de": ("Berlin", "Germany", "Europe/Berlin", 52.52, 13.40),
    "montreal.askapunk.net": ("Montréal, QC", "Canada", "America/Toronto", 45.50, -73.57),
    "toronto.askapunk.net": ("Toronto, ON", "Canada", "America/Toronto", 43.65, -79.38),
    "philly.askapunk.net": ("Philadelphia, PA", "US", "America/New_York", 39.95, -75.16),
}
GENRE = re.compile(r"\b(screamo|skramz)\b", re.I)


def songkick(shows, active, names, today):
    ids = confirmed_ids(shows, names, [])
    index = artist_index(active, names)
    artists = sorted(set(index) | set(ids))
    events = []
    for i, artist in enumerate(artists, 1):
        try:
            html = fetch(f"{SONGKICK}/artists/{artist}/calendar", artist + ".html", delay=1.2)
            events.extend(calendar(artist, html))
        except HTTPError as exc:
            if exc.code != 404:
                raise
            LOG.warning("Removed calendar %s", artist)
        if i % 20 == 0 or i == len(artists):
            LOG.info("Songkick %d/%d calendars, %d listings", i, len(artists), len(events))
    listed.update(SONGKICK + urlsplit(e["url"]).path for e in events
                  if e.get("eventStatus", "").endswith("EventScheduled"))
    ids = confirmed_ids(shows, names, events)
    discover(ids, names, shows, events, index)
    ids = {artist: slug for artist, slug in ids.items() if slug in active}
    merge(shows, events, ids, names, today)
    LOG.info("Songkick verified %d artist IDs", len(ids))


def add_link(show, kind, label, url):
    if not any(src["url"] == url for src in show["src"]):
        show["src"].append({"k": kind, "label": label, "url": url})


def lineup(title, names):
    slots = re.split(r"[,;|·•]|\s+(?:[+/&-]|with|w/)\s+", title, flags=re.I)
    return {next(iter(names[key])) for slot in [title, *slots]
            if len(names.get(key := normalize(slot), ())) == 1}


def gancio(shows, active, names, host, now):
    base = "https://" + host
    events = json.loads(fetch(base + "/api/events", host))
    if not isinstance(events, list) or not events:
        raise ValueError(f"No events from {host}")
    known = {src["url"]: show for show in shows for src in show["src"]}
    for event in events:
        if not now <= event["start_datetime"] <= now + 183 * 86400:
            continue
        url = base + "/event/" + quote(event["slug"], safe="")
        listed.add(url)
        show = known.get(url)
        tags = event.get("tags") or []
        matches = (lineup(event["title"], names) | exact_acts(tags, names, active.keys())) & active.keys()
        if not matches:
            continue
        confirmed = show and matches.intersection(show["bands"])
        if not confirmed and not GENRE.search(" ".join([event["title"], *tags])):
            continue
        bands = sorted(s for s in matches if len(active[s].split()) >= 2 and len(active[s]) >= 8)
        if not bands:
            continue
        if not show:
            origin = urlsplit(event.get("apUserApId") or base).hostname
            place = event.get("place") or {}
            if origin not in CITIES or not place.get("name"):
                continue
            city, country, zone, lat, lon = CITIES[origin]
            if origin != host and slugify(city.split(",")[0]) not in slugify(place.get("address") or ""):
                continue
            day = datetime.fromtimestamp(event["start_datetime"], ZoneInfo(zone)).date().isoformat()
            show = next((s for s in shows if s["date"] == day and s["city"] == city
                         and set(s["bands"]).intersection(bands)), None)
            if not show:
                show = dict(date=day, city=city, country=country, lat=lat, lon=lon,
                            venue=place["name"], bands=[], src=[])
                shows.append(show)
            known[url] = show
        show["bands"].extend(b for b in bands if b not in show["bands"])
        add_link(show, "askapunk" if host.endswith(".askapunk.net") else "other",
                 "Ask a Punk" if host.endswith(".askapunk.net") else host, url)
        if event.get("media"):
            show.setdefault("flyer", base + "/media/" + quote(event["media"][0]["url"], safe=""))
    LOG.info("%s: %d listings", host, len(events))


# Keep the venue coordinates even when a feed supplies a neighbourhood as the city.
ALIASES = {
    ("Colombia", "bogota"): "Bogotá",
    ("UK", "new-cross"): "London",
    ("UK", "camden"): "London",
    ("UK", "walthamstow"): "London",
    ("US", "new-york-city-ny"): "New York, NY",
    ("US", "manhattan-ny"): "New York, NY",
    ("US", "brooklyn-ny"): "New York, NY",
    ("US", "ridgewood-ny"): "New York, NY",
    ("US", "la-jolla-ca"): "San Diego, CA",
}


def city_name(country, city):
    city = " ".join(city.split())
    return ALIASES.get((country, slugify(city)), city)


def clean_cities(shows):
    labels = {}
    for show in shows:
        # Some feeds give the province instead of the municipality.
        if show["country"] == "Argentina" and show.get("venue") == "Balneario Municipal Alejandro Roca":
            show["city"] = "Alejandro Roca"
        city = city_name(show["country"], show["city"])
        key = show["country"], slugify(city) or city
        if key not in labels or (labels[key].isascii() and not city.isascii()):
            labels[key] = city
    for show in shows:
        city = city_name(show["country"], show["city"])
        show["city"] = labels[show["country"], slugify(city) or city]


def record(shows, day, place, venue, bands, label, url, flyer=None):
    city, country, lat, lon = place
    city = city_name(country, city)
    hits = [s for s in shows if s["date"] == day and s["city"] == city and s["country"] == country
            and (normalize(venue) == normalize(s["venue"]) and venue != "TBA" or bands.intersection(s["bands"]))]
    if len(hits) > 1 or not bands or not venue or not url.startswith("https://"):
        return
    if hits:
        show = hits[0]
        if show["venue"] == "TBA":
            show["venue"] = venue
    else:
        show = dict(date=day, city=city, country=country, lat=lat, lon=lon, venue=venue, bands=[], src=[])
        shows.append(show)
    show["bands"].extend(sorted(bands.difference(show["bands"])))
    add_link(show, "other", label, url)
    if flyer and flyer.startswith("https://"):
        show.setdefault("flyer", flyer)
    return show


# City centres for listings without venue coordinates.
US_CITIES = {
    "New York, NY": (40.713, -74.006), "Los Angeles, CA": (34.052, -118.244),
    "San Francisco, CA": (37.775, -122.419), "Chicago, IL": (41.88, -87.63),
    "Miami, FL": (25.762, -80.192), "Austin, TX": (30.267, -97.743),
    "Nashville, TN": (36.162, -86.782), "Portland, OR": (45.515, -122.679),
    "Denver, CO": (39.739, -104.99), "Washington, DC": (38.907, -77.037),
    "Pittsburgh, PA": (40.44, -79.996), "Philadelphia, PA": (39.95, -75.16),
    "San Diego, CA": (32.716, -117.161), "Santa Cruz, CA": (36.974, -122.031),
    "Eugene, OR": (44.052, -123.087), "Seattle, WA": (47.606, -122.332),
    "Las Vegas, NV": (36.17, -115.14), "Phoenix, AZ": (33.45, -112.07),
    "Richmond, VA": (37.54, -77.44), "Baltimore, MD": (39.29, -76.61),
}


def page_for(host, path):
    return BeautifulSoup(fetch("https://" + host + path, "probe-" + host), "html.parser")


def structured(page):
    for script in page.select('script[type="application/ld+json"]'):
        data = json.loads(script.string)
        yield from data if isinstance(data, list) else data.get("@graph", [data])


def genre_events(shows, active, names, today, area):
    # Sounds Like Tonight lists only the headliner on some tour dates.
    page = BeautifulSoup(fetch(f"https://soundsliketonight.com/{area}/screamo", "slt-" + area), "html.parser")
    groups = [g for g in structured(page) if g.get("@type") == "ItemList"]
    if not groups:
        raise ValueError("Missing event list")
    for item in groups[0]["itemListElement"]:
        url = item.get("url", "")
        match = re.fullmatch(r"https://soundsliketonight\.com/show/([a-z-]+-(\d{4}-\d\d-\d\d)-[a-z0-9-]+)", url)
        if not match or not today <= date.fromisoformat(match[2]) <= today + timedelta(days=183):
            continue
        # The URL carries the venue's local date. JSON-LD uses UTC.
        day = match[2]
        detail = BeautifulSoup(fetch(url, "show-" + match[1]), "html.parser")
        event = next((e for e in structured(detail) if e.get("@type") == "MusicEvent"), None)
        if not event:
            continue
        loc = event["location"]
        addr = loc["address"]
        city = city_name("US", addr["addressLocality"] + ", " + addr["addressRegion"])
        if city not in US_CITIES or addr["addressCountry"] != "US":
            continue
        coords = US_CITIES[city]
        label = "Sounds Like Tonight"
        if not today <= date.fromisoformat(day) <= today + timedelta(days=183) or not event.get("eventStatus", "").endswith("EventScheduled"):
            continue
        roster = event.get("performer") or []
        bands = set()
        for p in roster if isinstance(roster, list) else [roster]:
            opts = names.get(normalize(p["name"]), set())
            if len(opts) == 1:
                bands.update(opts & active.keys())
        known = {b for s in shows for b in s["bands"]}
        if not any(b in known or len(active[b].split()) >= 2 and len(active[b]) >= 8 for b in bands):
            continue
        record(shows, day, (city, "US", *coords), loc["name"], bands, label, url)


def gel(shows, active, names, today):
    # The venue calendar links to separate bills for each festival day.
    base = "https://gel.now"
    page = BeautifulSoup(fetch(base + "/venues/65", "gel-venues-65"), "html.parser")
    venue = page.select_one("h1").get_text(strip=True)
    links = page.select('a[href^="/events/"]')
    if not links:
        raise ValueError("Missing GEL venue calendar")
    for card in links:
        path = card["href"]
        title = card.select_one("h3").get_text(strip=True)
        fest = re.match(r"(.+?)\s*\|\s*Day\s+(\d+)\b", title, re.I)
        if not re.fullmatch(r"/events/\d+", path) or not (fest or GENRE.search(title) or lineup(title, names)):
            continue
        detail = BeautifulSoup(fetch(base + path, "gel" + path.replace("/", "-")), "html.parser")
        stamp = detail.select_one("h1 + p") or detail.select_one("p")
        day = datetime.strptime(stamp.get_text(strip=True).split(" · ")[0], "%A, %B %d, %Y").date()
        if not today <= day <= today + timedelta(days=183):
            continue
        artists = [a.get_text(strip=True) for a in detail.select('a[href^="/artists/"]')]
        bands = roster_names(artists, names) & active.keys()
        if not bands or not (GENRE.search(detail.get_text(" ", strip=True)) or len(bands) >= 2 or
                             any(len(active[b].split()) >= 2 and len(active[b]) >= 8 for b in bands)):
            continue
        if fest and int(fest[2]) > 1:
            start = (day - timedelta(days=int(fest[2]) - 1)).isoformat()
            for s in shows:
                if s["date"] == start and s["venue"] == venue and s["city"] == "London" and set(s["bands"]) <= bands and any(
                        slugify(fest[1]) in src["url"] and src["label"] == "PUNX UK" for src in s["src"]):
                    s["date"] = day.isoformat()
        poster = detail.select_one('meta[property="og:image"]')
        show = record(shows, day.isoformat(), ("London", "UK", 51.476, -0.038), venue, bands,
                      "GEL", base + path, poster["content"] if poster else None)
        if show and fest:
            show["festival"] = fest[1]
            if poster and poster["content"].startswith("https://api.gel.now/") and show.get("flyer", "").startswith("https://images.rlve.uk/"):
                show["flyer"] = poster["content"]


def local_calendar(shows, active, names, today, host, path):
    page = page_for(host, path)
    if host == "www.farewellyouth.com":
        poster = page.select_one('meta[property="og:image"]')
        artists = {normalize(a.get_text(strip=True)) for a in page.select('a[href*="/line-up/"]')}
        bands = {next(iter(names[n])) for n in artists if len(names.get(n, ())) == 1}
        for s in shows:
            if s["venue"] == "Farewell Youth Fest" and poster and s["date"][:4] in poster["content"] and len(bands.intersection(s["bands"])) >= 2:
                extra = {b for b in bands & active.keys() if len(active[b].split()) >= 2}
                s["bands"].extend(sorted(extra.difference(s["bands"])))
                add_link(s, "other", "festival", "https://" + host + path)
        return
    selector = {"www.punx.co.uk": "li.r3n-gig-row", "www.pieshopdc.com": ".ec-col-item",
                "www.dltsgdom.com": "article.eventlist-event--upcoming"}[host]
    cards = page.select(selector)
    if not cards:
        raise ValueError("Missing calendar rows")
    for card in cards:
        flyer = None
        if host == "www.punx.co.uk":
            link = card.select_one(".r3n-gig-event-link")
            town = card.select_one(".r3n-gig-town")
            room = card.select_one(".r3n-gig-venue")
            if not link or not town or not room:
                continue
            day = card.select_one(".r3n-gig-date")["datetime"]
            venue, city = room.get_text(strip=True), town.get_text(strip=True)
            title = " | ".join(a.get_text(strip=True) for a in card.select(".r3n-gig-lineup a"))
            image = card.select_one(".r3n-gig-flyer img[src]")
            flyer = image["src"] if image else None
            label = "PUNX UK"
        elif host == "www.pieshopdc.com":
            link = card.select_one('a.webflow-link[href^="/shows/"]')
            if not link or not card.select_one(".start-date"):
                continue
            day = datetime.strptime(card.select_one(".start-date").get_text(strip=True), "%B %d, %Y").date().isoformat()
            title = card.select_one(".title").get_text(strip=True)
            city, venue, label = "Washington, DC", "Pie Shop", "Pie Shop"
        else:
            link = card.select_one(".eventlist-title-link")
            room = card.select_one(".eventlist-meta-address")
            if not link or not room:
                continue
            day = card.select_one("time[datetime]")["datetime"]
            title = link.get_text(strip=True)
            city, venue, label = "Pittsburgh, PA", room.get_text(strip=True).removesuffix("(map)").strip(), "DLTSGDOM"
        if not today <= date.fromisoformat(day) <= today + timedelta(days=183):
            continue
        bands = lineup(title, names) & active.keys()
        if not bands:
            continue
        url = urljoin("https://" + host, link["href"])
        existing = [s for s in shows if s["date"] == day and s["city"] == city and bands.intersection(s["bands"])]
        if len(existing) == 1:
            add_link(existing[0], "other", label, url)
            if flyer and flyer.startswith("https://"):
                existing[0].setdefault("flyer", flyer)
        elif city in US_CITIES and GENRE.search(card.get_text(" ", strip=True)) and any(len(active[b].split()) >= 2 for b in bands):
            record(shows, day, (city, "US", *US_CITIES[city]), venue, bands, label, url)


@lru_cache(maxsize=1)
def us_places():
    states = "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
    regions = json.loads((ROOT / "assets/show-places.json").read_text())["regions"]
    regions = sorted((name, places) for code, name, places in regions if code == "US")
    if len(regions) != len(states):
        raise ValueError("Unexpected US regions")
    cities = {}
    for state, (_, places) in zip(states, regions):
        for lat, lon, name in places:
            cities[name + ", " + state] = (lat, lon)
    cities.update(US_CITIES)
    cities["Brooklyn, NY"] = (40.68, -73.94)
    by_name = defaultdict(dict)
    for name, coords in cities.items():
        town, state = name.split(", ")
        by_name[slugify(town)][state] = (name, "US", *coords)
    return by_name


def roster_names(artists, names):
    index = defaultdict(set)
    for name, options in names.items():
        index[slugify(name)].update(options)
    return {next(iter(ids)) for artist in artists if len(ids := index[slugify(artist)]) == 1}


def preshow(shows, names, today):
    url = "https://www.zegemabeachrecords.com/specials/preshow"
    page = BeautifulSoup(fetch(url, "zbr-specials-preshow"), "html.parser")
    text = page.get_text(" ", strip=True)
    heading = re.search(r"ZBR FEST Pre-show (20\d\d) \((\w+) (\d+)", text, re.I)
    if not heading or "in Victoria on Vancouver Island at Friendship Hall" not in text:
        return
    day = datetime.strptime(" ".join(heading.groups()), "%Y %B %d").date()
    if not today <= day <= today + timedelta(days=183):
        return
    artists = re.findall(r"\d:\d\d(?:pm)?\s+([^\d:]+?)\s+\d+:\d\d-", text)
    bands = roster_names(artists, names)
    if len(bands) < 2:
        raise ValueError("Missing pre-show lineup")
    place = ("Victoria, BC", "Canada", 48.436, -123.352)
    for s in shows:
        if s["date"] == day.isoformat() and s["venue"] == "Friendship Hall" and bands.intersection(s["bands"]):
            s.update(zip(("city", "country", "lat", "lon"), place))
    image = page.select_one('meta[property="og:image"]')
    flyer = image["content"].replace("http://", "https://") if image else None
    show = record(shows, day.isoformat(), place, "Friendship Hall", bands, "ZBR", url, flyer)
    if show:
        show["festival"] = "Zegema Beach Records Fest"


EXTRA = "https://events.extrachill.com"


def extra_fetch(url, key, delay=1):
    try:
        return fetch(url, key, delay=delay)
    except HTTPError as exc:
        if exc.code not in (502, 503, 504):
            raise
        LOG.warning("Extra Chill HTTP %s, retrying %s", exc.code, url)
        return fetch(url, key, delay=5)


def extra_targets(active, names):
    # Index support acts as well as headliners. Some new listings appear in
    # the upcoming sitemap before their artists have their own pages.
    index = extra_fetch(EXTRA + "/wp-sitemap.xml", "ec-index")
    parts = re.findall(rb"/(wp-sitemap-(?:taxonomies-artist|upcoming)-\d+\.xml)</loc>", index)
    if not parts:
        raise ValueError("Missing Extra Chill sitemaps")
    keys = defaultdict(set)
    titles = defaultdict(set)
    for name, slugs in names.items():
        key = slugify(name)
        if key and slugs & active.keys():
            keys[key.replace("-", "")].add(name)
            if len(key) >= 6:
                titles[key].add(name)
    found = set()
    max_words = max((key.count("-") + 1 for key in titles), default=0)
    for part in parts:
        path = part.decode()
        data = extra_fetch(EXTRA + "/" + path, "ec-" + path)
        for kind, token in re.findall(rb"<loc>https://events\.extrachill\.com/(artist|events)/([^/<]+)</loc>", data):
            slug = token.decode()
            if kind == b"artist":
                found.update(keys.get(slug.replace("-", ""), ()))
            else:
                words = slug.split("-")
                for i in range(len(words)):
                    for end in range(i + 1, min(i + max_words, len(words)) + 1):
                        found.update(titles.get("-".join(words[i:end]), ()))
    return sorted(found)


def extra_search(query, today):
    rows = []
    for page in range(1, 6):
        params = urlencode({"search": query, "page": page})
        url = EXTRA + "/wp-json/extrachill/v1/events/calendar?" + params
        # Three workers, each below 40 uncached requests/minute.
        raw = extra_fetch(url, "ec-" + sha256(params.encode()).hexdigest(), delay=1.6)
        payload = json.loads(raw)
        dates = payload["dates"]
        for group in dates:
            for event in group["events"]:
                day = (event.get("datetime") or group["date"])[:10]
                if in_window(day, today) and event.get("status") == "EventScheduled":
                    rows.append((day, event))
                    listed.add(event.get("permalink") or "")
        # A broad search like "April" returns thousands of unrelated events.
        if (not payload["has_more"] or not dates or payload["total"] > 100
                or dates[-1]["date"] > (today + timedelta(days=183)).isoformat()):
            break
    return rows


def extra_listings(queries, today):
    events = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {q: pool.submit(extra_search, q, today) for q in queries}
        for i, (query, job) in enumerate(jobs.items(), 1):
            try:
                for day, event in job.result():
                    events[event["id"]] = day, event
            except (OSError, ValueError, KeyError) as exc:
                LOG.warning("Extra Chill %r incomplete: %s", query, exc)
                if "Extra Chill" not in failures:
                    failures.append("Extra Chill")
            if i % 25 == 0:
                LOG.info("Extra Chill %d/%d searches, %d listings", i, len(queries), len(events))
    return events.values()


def extra_key(name):
    return slugify(unescape(name).replace("'", "").replace("’", ""))


def extra_coords(venue):
    if venue.get("latitude") is not None and venue.get("longitude") is not None:
        return float(venue["latitude"]), float(venue["longitude"])
    if venue["country"] == "US":
        place = us_places().get(slugify(venue["city"]), {}).get(venue.get("state"))
        return place[2:] if place else None
    regions = json.loads((ROOT / "assets/show-places.json").read_text())["regions"]
    matches = [(lat, lon) for code, _, places in regions if code == venue["country"]
               for lat, lon, name in places if normalize(name) == normalize(venue["city"])]
    return matches[0] if len(matches) == 1 else None


def extra_chill(shows, active, names, homes, today):
    queries = extra_targets(active, names)
    LOG.info("Extra Chill: %d indexed names", len(queries))
    lookup = defaultdict(set)
    for name, slugs in names.items():
        key = extra_key(name)
        if key:
            lookup[key].update(slugs)
    countries = {code: country for code, _, country in homes.values() if code and country}
    countries.update(US="US", GB="UK")
    confirmed = defaultdict(list)
    candidates = []
    for day, event in extra_listings(queries, today):
        venue = event.get("venue") or {}
        code, town, room = venue.get("country"), venue.get("city"), venue.get("name")
        url = event.get("permalink") or ""
        if code not in countries or not town or not room or not url.startswith(EXTRA + "/events/"):
            continue
        country = countries[code]
        state = venue.get("state")
        if code in ("US", "CA") and not state:
            continue
        city = city_name(country, town + ", " + state if code in ("US", "CA") else town)
        # Festivals can repeat the entire weekend's roster on each day.
        if (event.get("occurrence_context") or {}).get("is_multi_day") or re.search(
                r"\bday\s*\d+\b", event["title"], re.I):
            continue
        bands = set()
        roster = {extra_key(term["name"]) for term in ((event.get("taxonomies") or {}).get("artist") or [])}
        roster.discard("")
        for key in roster:
            options = lookup.get(key, set())
            if len(options) == 1:
                bands.update(options & active.keys())
        if not bands:
            continue
        known = [s for s in shows if s["date"] == day and s["country"] == country and s["city"] == city
                 and bands.intersection(s["bands"])]
        if len(known) == 1:
            for band in bands.intersection(known[0]["bands"]):
                confirmed[band].append((date.fromisoformat(day), roster))
        candidates.append((day, event, country, city, bands, roster, known))

    existing_urls = {src["url"] for s in shows for src in s["src"]}
    for day, event, country, city, bands, roster, known in candidates:
        venue, url = event["venue"], event["permalink"]
        if url in existing_urls:
            continue
        if len(known) == 1:
            show = known[0]
            if any(src["url"].startswith(EXTRA + "/") for src in show["src"]):
                continue
            add_link(show, "other", "Extra Chill", url)
        else:
            # A matching tour needs two other shared artists on a known nearby date.
            domestic = {b for b in bands if homes[b][0] == venue["country"]}
            verified = {b for b in domestic if slugify(homes[b][1] or "") == slugify(venue["city"])
                        or len(active[b]) >= 15 or len(active[b].split()) >= 3 and len(active[b]) >= 10}
            if len(domestic) >= 2:
                verified = domestic
            for b in bands:
                if any(0 < abs((date.fromisoformat(day) - other).days) <= 14 and len(roster & bill) >= 3
                       for other, bill in confirmed[b]):
                    verified.add(b)
            if (known or not verified or any(s["date"] == day and bands.intersection(s["bands"]) for s in shows)
                    or any(s["date"] == day and s["city"] == city and s["venue"] == venue["name"] for s in shows)):
                continue
            coords = extra_coords(venue)
            if not coords:
                continue
            show = record(shows, day, (city, country, *coords), venue["name"], verified, "Extra Chill", url)
        source = event.get("source") or {}
        if show and str(source.get("url")).startswith(("https://", "http://")):
            add_link(show, "other", source.get("name") or "Original listing", source["url"])


def r5(shows):
    page = BeautifulSoup(fetch("https://r5productions.com/", "r5productions.com"), "html.parser")
    for card in page.select(".eventWrapper"):
        link = card.select_one(".eventTitleDiv a[href]")
        if not link:
            continue
        for show in shows:
            if show["city"] == "Philadelphia, PA" and show.get("festival") and normalize(show["festival"]) in normalize(link.get_text()):
                if show["date"][:4] in link.get_text():
                    add_link(show, "other", "R5", link["href"])


def regional_page(url):
    return BeautifulSoup(regional_feed(url), "html.parser")


def regional_feed(url, ttl=36):
    parts = urlsplit(url)
    key = parts.hostname + "-" + slugify(parts.path + "?" + parts.query)
    if len(key) > 200 or not url.isascii():
        key = parts.hostname + "-" + sha256(url.encode()).hexdigest()
    return fetch(url, key, ttl=ttl)


def image_url(page):
    tag = page.select_one('meta[property="og:image"]')
    return tag.get("content") if tag else None


def in_window(day, today):
    return today.isoformat() <= day <= (today + timedelta(days=183)).isoformat()


def field(card, selector):
    element = card.select_one(selector)
    return element.get_text(" ", strip=True) if element else ""


def exact_acts(artists, names, allowed):
    result = set()
    for artist in artists:
        options = names.get(normalize(artist), set())
        if len(options) == 1:
            result.update(options & allowed)
    return result


# Venue neighbourhoods are more useful for short distance filters than Tokyo's centre.
TOKYO = {
    "shinjuku": ("Tokyo", "Japan", 35.695, 139.704),
    "shibuya": ("Tokyo", "Japan", 35.661, 139.698),
    "nishi-eifuku": ("Tokyo", "Japan", 35.678, 139.635),
    "kichijoji": ("Musashino", "Japan", 35.705, 139.576),
    "shimokitazawa": ("Tokyo", "Japan", 35.662, 139.668),
    "koenji": ("Tokyo", "Japan", 35.705, 139.65),
    "ikebukuro": ("Tokyo", "Japan", 35.729, 139.711),
    "shindaita": ("Tokyo", "Japan", 35.663, 139.66),
    "shin-okubo": ("Tokyo", "Japan", 35.701, 139.703),
}
VENUE_HOSTS = {"jam.rinky.info", "warp.rinky.info", "9spices.rinky.info", "www.antiknock.net", "www-shibuya.jp"}


def regional_flyer(show, url):
    # Some feeds put artist photos in the flyer field. Prefer portrait or square
    # images and verify that the file is readable outside the listing page.
    if not show or show.get("flyer") or not isinstance(url, str):
        return
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in VENUE_HOSTS | {
        "tokyogigguide.com", "www.tokyogigguide.com", "giggly.uk", "sp-ao.shortpixel.ai", "d13rtcers002cb.cloudfront.net",
        "www.glazart.com", "www.skeppetgbg.se", "assets.pentasnasional.com", "gigsplay.com",
    }:
        return
    url = quote(url, safe=":/?&=+%#@,~-")
    try:
        key = "poster-" + sha256(url.encode()).hexdigest()
        raw = fetch(url, key, ttl=720)
        with Image.open(BytesIO(raw)) as image:
            if image.width > image.height or image.width < 200:
                return
            image.verify()
        # Giggly also serves portrait artist photos as event flyers.
        if parts.hostname == "giggly.uk":
            annotation = CACHE / (key + ".txt")
            if not annotation.exists() or annotation.stat().st_mtime < (CACHE / key).stat().st_mtime:
                text = subprocess.run(["tesseract", "stdin", "stdout", "--psm", "11"],
                                      input=raw, capture_output=True, timeout=30, check=True).stdout
                annotation.write_bytes(text)
            if not re.search(rb"[A-Za-z0-9]{4}", annotation.read_bytes()):
                return
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, subprocess.SubprocessError) as exc:
        LOG.warning("Skipping flyer from %s: %s", parts.hostname, exc)
        return
    show["flyer"] = url


def glazart(shows, today):
    page = regional_page("https://www.glazart.com/agenda-concerts/")
    for link in page.select('a.item-link[href^="https://www.glazart.com/"][aria-label]'):
        title = link["aria-label"]
        if not re.match(r"^\d\d\.\d\d\.\d\d\b", title):
            continue
        day = datetime.strptime(title[:8], "%d.%m.%y").date().isoformat()
        if not in_window(day, today):
            continue
        for show in shows:
            if (show["date"] != day or show["city"] != "Paris" or normalize(show["venue"]) != "glazart"
                    or not any(slug in slugify(title) for slug in show["bands"])):
                continue
            add_link(show, "other", "Glazart", link["href"])
            if not show.get("flyer"):
                detail = regional_page(link["href"])
                img = detail.select_one('img[src*="FLYER" i]')
                if img:
                    regional_flyer(show, img["src"])


def radar(shows, names, domestic, today):
    base = "https://tokyo-gig-radar.com"
    index = regional_page(base + "/bands/")
    titles = index.select(".item-title")
    if not titles:
        raise ValueError("Missing Tokyo Gig Radar artist index")
    links = set()
    for title in titles:
        artist = title.find_parent("a")
        if not artist or not re.fullmatch(r"/bands/[\w-]+/", artist.get("href", "")):
            continue
        if not re.match(r"[1-9]\d* upcoming", field(artist, ".item-count")):
            continue
        if not exact_acts([title.get_text(strip=True)], names, domestic):
            continue
        page = regional_page(base + artist["href"])
        for card in page.select("article.show-card[data-date]"):
            detail = card.select_one('h3 a[href^="/shows/"]')
            if detail and in_window(card["data-date"], today):
                links.add(base + detail["href"])
    LOG.info("Tokyo Gig Radar: %d artist listings, %d candidate shows", len(titles), len(links))
    for url in sorted(links):
        page = regional_page(url)
        for event in structured(page):
            if event.get("@type") != "MusicEvent" or "Cancelled" in event.get("eventStatus", ""):
                continue
            loc = event["location"]
            day = event["startDate"][:10]
            place = TOKYO.get(normalize(loc["address"]["addressLocality"]))
            bands = exact_acts([p["name"] for p in event["performer"]], names, domestic)
            if not place or not in_window(day, today):
                continue
            show = record(shows, day, place, loc["name"], bands, "Tokyo Gig Radar", url)
            official = next((a["href"] for a in page.select("a[href]") if "Venue event details" in a.get_text()), "")
            official = re.sub("^http:", "https:", official)
            parts = urlsplit(official)
            if not show or parts.scheme != "https" or parts.hostname not in VENUE_HOSTS:
                continue
            add_link(show, "other", "venue", official)
            if show.get("flyer"):
                continue
            venue = regional_page(official.split("#")[0])
            if parts.fragment:
                # A monthly listing's social image belongs to the whole calendar.
                item = venue.find(id=parts.fragment)
                img = item.select_one("img") if item else None
                flyer = (img.get("data-src") or img.get("src")) if img else None
            else:
                flyer = image_url(venue)
            regional_flyer(show, flyer)


def guide_acts(title, names, domestic):
    # The guide lists performers as a bill, often with genre or country in brackets.
    bill = re.sub(r"\s*\([^()]*\)", "", title)
    return lineup(bill.replace(" / ", " | ").replace("、", ","), names) & domestic


def guide_event(shows, page, names, domestic, today, url):
    stamp = page.select_one('meta[itemprop="startDate"]')
    venue = page.select_one('[itemprop="location"] meta[itemprop="name"]')
    title = field(page, "h1.componentheading")
    if not stamp or not venue or re.search(r"cancelled|canceled|postponed|中止|延期", title, re.I):
        return
    day = stamp["content"][:10]
    bands = guide_acts(title, names, domestic)
    if not bands or not in_window(day, today):
        return
    area = normalize(field(page, 'dd[itemprop="addressLocality"]'))
    place = TOKYO.get(area)
    frame = page.select_one('iframe[src*="maps.google.com/maps"]')
    coords = frame and re.search(r"q=loc:([\d.]+),\+?([\d.]+)", frame["src"])
    if coords:
        lat, lon = map(float, coords.groups())
        if not (35.50 <= lat <= 35.85 and 139.35 <= lon <= 139.95):
            return
        if not place:
            # The guide also includes cities beyond Tokyo's central wards.
            if not (35.60 <= lat <= 35.78 and 139.63 <= lon <= 139.87):
                return
            place = ("Tokyo", "Japan", lat, lon)
        place = (*place[:2], lat, lon)
    if not place:
        LOG.info("Skipping unlocated Tokyo Gig Guide show %s", url)
        return
    show = record(shows, day, place, venue["content"], bands, "Tokyo Gig Guide", url)
    if not show:
        return
    for anchor in page.select("a[href]"):
        ticket = anchor["href"].split("?")[0]
        if re.fullmatch(r"https://(?:t\.)?livepocket\.jp/e/[\w-]+/?", ticket):
            add_link(show, "other", "LivePocket", ticket)
        elif re.fullmatch(r"https://tiget\.net/events/\d+", ticket):
            add_link(show, "other", "TIGET", ticket)
    flyer = page.select_one('a.flyerimage[href*="/images/jem/events/"]')
    if flyer:
        regional_flyer(show, urljoin(url, flyer["href"]))


def tokyo_guide(shows, names, domestic, today):
    base = "https://tokyogigguide.com"
    offset = 0
    count = 0
    links = set()
    while True:
        page = regional_page(base + "/en/gigs" + (f"?start={offset}" if offset else ""))
        rows = page.select("li.jem-event")
        if not rows:
            raise ValueError("Missing Tokyo Gig Guide calendar rows")
        count += len(rows)
        for row in rows:
            stamp = row.select_one('meta[itemprop="startDate"]')
            link = row.select_one('h4 a[href^="/en/gigs/event/"]')
            if not stamp or not link or not in_window(stamp["content"][:10], today):
                continue
            if guide_acts(link.get_text(" ", strip=True), names, domestic):
                links.add(base + link["href"])
        offsets = [int(m[1]) for a in page.select("a[href]")
                   if (m := re.fullmatch(r"/en/gigs\?start=(\d+)", a["href"])) and int(m[1]) > offset]
        if not offsets or all(t["content"][:10] > (today + timedelta(days=183)).isoformat()
                              for t in page.select('li.jem-event meta[itemprop="startDate"]')):
            break
        offset = min(offsets)
    LOG.info("Tokyo Gig Guide: %d listings, %d candidate shows", count, len(links))
    for url in sorted(links):
        guide_event(shows, regional_page(url), names, domestic, today, url)


def tiget(shows, active, names, domestic, today):
    base = "https://tiget.net"
    links = set()
    for slug in sorted(domestic):
        artist = active[slug]
        if len(artist) < 6 or not artist.isascii() or len(names[artist]) != 1:
            continue
        search = regional_page(base + "/events?" + urlencode({"q[words]": artist.upper()}))
        for a in search.select('a[href^="/events/"]'):
            if re.fullmatch("/events/[0-9]+", a["href"]) and artist in normalize(a.get_text(" ")):
                links.add(base + a["href"])
    for url in sorted(links):
        page = regional_page(url)
        artists = [a.get_text(strip=True) for a in page.select('a[href^="/performers/"]')]
        bands = exact_acts(artists, names, domestic)
        # TIGET sometimes includes literal newlines in JSON and omits the venue for streams.
        for script in page.select('script[type="application/ld+json"]'):
            event = json.loads(script.string, strict=False)
            if not isinstance(event, dict) or not event.get("location") or "Cancelled" in event.get("eventStatus", ""):
                continue
            loc = event["location"]
            day = event["startDate"][:10]
            city = (loc.get("address") or {}).get("addressLocality")
            place = {"杉並区": TOKYO["nishi-eifuku"], "新宿区": TOKYO["shin-okubo"], "武蔵野市": TOKYO["kichijoji"], "渋谷区": TOKYO["shibuya"],
                     "大阪市": ("Osaka", "Japan", 34.694, 135.502), "神戸市": ("Kobe", "Japan", 34.69, 135.195)}.get(city)
            if place and in_window(day, today):
                show = record(shows, day, place, loc["name"], bands, "TIGET", url)
                regional_flyer(show, image_url(page))


def concerts_punk(shows, active, names, domestic, today):
    base = "https://www.concertspunk.fr"
    events = json.loads(regional_feed(base + "/api/map_locations.php?country=fr"))
    if not isinstance(events, list) or not events:
        raise ValueError("Missing ConcertsPunk map listings")
    # The map supplies the venue in the title. Only open matching bills for city and status.
    for lat, lon, title, path, *_ in events:
        match = re.fullmatch(r"/(\d{4}-\d\d-\d\d)-[^/]+", path)
        if not match or not in_window(match[1], today):
            continue
        parts = re.split(r"\s+(?:@|at)\s+", title, maxsplit=1)
        if len(parts) != 2:
            continue
        bands = lineup(parts[0], names) & active.keys()
        if not bands or not (41 <= lat <= 52 and -6 <= lon <= 10):
            continue
        url = base + path
        for event in structured(regional_page(url)):
            if event.get("@type") != "MusicEvent" or not event.get("eventStatus", "").endswith("EventScheduled"):
                continue
            if event.get("startDate", "")[:10] != match[1] or normalize(event.get("name", "")) != normalize(title):
                continue
            address = event.get("location", {}).get("address", {})
            city = address.get("addressLocality")
            if not city or address.get("addressCountry") not in ("FR", "France"):
                continue
            if not (any(len(active[b]) >= 7 for b in bands & domestic)
                    or GENRE.search(event.get("description", "")) or len(bands) >= 2):
                continue
            record(shows, match[1], (city, "France", lat, lon), parts[1], bands, "ConcertsPunk", url)
            break
    LOG.info("ConcertsPunk: %d map entries", len(events))


def giggly(shows, active, names, domestic, today):
    root = "https://giggly.uk"
    index = regional_feed(root + "/sitemap.xml").decode()
    maps = re.findall(r"<loc>(https://giggly\.uk/sitemaps/events-\d+\.xml)</loc>", index)
    if not maps:
        raise ValueError("Missing Giggly event sitemaps")
    # Filter sitemap slugs locally. Tour names, venues and artist names share the URL.
    candidates = {slugify(name) for slug, name in active.items()
                  if len(name) >= 7 and (slug in domestic or "-" in slugify(name) or len(name) >= 11)}
    pattern = re.compile(r"(?:^|-)(?:" + "|".join(map(re.escape, sorted(candidates - {""}))) + r")(?:-|$)")
    links = set()
    for sitemap in maps:
        for path, stamp in re.findall(r"<loc>https://giggly\.uk/events/([^<]+?)-(\d\d-\d\d-\d{4})</loc>", regional_feed(sitemap).decode()):
            if pattern.search(path) and in_window(stamp[6:] + "-" + stamp[3:5] + "-" + stamp[:2], today):
                links.add(root + "/events/" + path + "-" + stamp)
    LOG.info("Giggly: %d candidate pages from %d sitemaps", len(links), len(maps))
    for url in sorted(links):
        for event in structured(regional_page(url)):
            if event.get("@type") != "MusicEvent" or not event.get("eventStatus", "").endswith("EventScheduled"):
                continue
            day = datetime.fromisoformat(event["startDate"]).astimezone(ZoneInfo("Europe/London")).date().isoformat()
            loc = event["location"]
            addr = loc["address"]
            if addr.get("addressCountry") not in {"GB", "UK", "United Kingdom"} or not in_window(day, today):
                continue
            city = city_name("UK", addr["addressLocality"])
            artists = [p["name"] for p in event.get("performer") or []]
            performers_on_bill = exact_acts(artists, names, active.keys())
            local = (performers_on_bill | lineup(event["name"], names)) & domestic
            # A support act can appear only in the promoter's lineup text.
            for line in (event.get("description") or "").splitlines():
                if "**" in line:
                    local.update(s for s in domestic if len(active[s].split()) >= 3 and
                                 re.search(r"(?<!\w)" + re.escape(active[s]) + r"(?!\w)", normalize(line)))
            if not local and not GENRE.search(event.get("description") or ""):
                continue
            bands = local | {b for b in performers_on_bill if len(active[b]) >= 8}
            same = [s for s in shows if s["date"] == day and s["city"] == city and bands.intersection(s["bands"])]
            if same and not any(slugify(s["venue"]) == slugify(loc["name"]) for s in same):
                LOG.warning("Conflicting venues in %s on %s, keeping saved venue: %s", city, day, url)
                continue
            geo = loc.get("geo") or {}
            if geo.get("latitude") is not None and geo.get("longitude") is not None:
                coords = float(geo["latitude"]), float(geo["longitude"])
            else:
                coords = next(((s["lat"], s["lon"]) for s in shows if s["country"] == "UK" and
                               s["city"] == city and s["venue"] == loc["name"]), None)
                postcode = addr.get("postalCode", "").replace(" ", "").upper()
                if not coords and re.fullmatch(r"[A-Z]{1,2}\d[A-Z0-9]?\d[A-Z]{2}", postcode):
                    result = json.loads(regional_feed("https://api.postcodes.io/postcodes/" + postcode, ttl=720))["result"]
                    coords = result["latitude"], result["longitude"]
                if not coords:
                    continue
            image = event.get("image")
            if isinstance(image, list):
                image = next(iter(image), None)
            show = record(shows, day, (city, "UK", *coords), loc["name"], bands, "Giggly", url)
            regional_flyer(show, image)
            if show:
                group_preshow(shows, show, event.get("description") or "")


def group_preshow(shows, show, description):
    # A promoter may name a festival only in the pre-show description.
    match = re.search(r": (?:A |The )?([\w &'-]{5,55}) pre[- ]show\b", description, re.I)
    if not match:
        return
    festival = match[1].strip()
    following = (date.fromisoformat(show["date"]) + timedelta(days=1)).isoformat()
    for other in shows:
        if other["date"] != following or other["city"] != show["city"] or other["country"] != show["country"]:
            continue
        if any(slugify(festival) in slugify(urlsplit(src["url"]).path) for src in other["src"]):
            show["festival"] = other.setdefault("festival", festival)


def pentas(shows, names, domestic, today):
    xml = regional_feed("https://pentasnasional.com/sitemap.xml").decode()
    urls = re.findall(r"<loc>(https://pentasnasional\.com/[\w-]+/events/[\w-]+)</loc>", xml)
    rooms = {"pbkl": "Petai Belalang", "rumah api": "Rumah Api"}
    for url in sorted(set(urls)):
        page = regional_page(url)
        stamp = page.select_one("time[datetime]")
        loc = page.find("dt", string=re.compile("^Location$", re.I))
        heading = page.find("h2", string=re.compile(r"^(?:Lineup|Performing acts):?$", re.I))
        if not stamp or not loc or not heading:
            continue
        day = datetime.fromisoformat(stamp["datetime"]).astimezone(ZoneInfo("Asia/Kuala_Lumpur")).date().isoformat()
        if not in_window(day, today):
            continue
        bands = exact_acts([li.get_text(" ", strip=True) for li in heading.parent.select("li")], names, domestic)
        location = loc.find_next_sibling("dd").get_text(" ", strip=True)
        venue = rooms.get(normalize(location.split(",")[0]))
        if not venue and location.lower().endswith(", kuala lumpur"):
            venue = location.split(",")[0]
        if venue and bands:
            poster = page.select_one('img[src*="/public-images/"]')
            show = record(shows, day, ("Kuala Lumpur", "Malaysia", 3.14, 101.70), venue, bands, "Pentas Nasional", url)
            if poster:
                regional_flyer(show, poster["src"])
    LOG.info("Pentas Nasional: %d event links", len(urls))


def calendar_rows(host, page, today):
    # Yield local dates. Monthly calendars can repeat a show after midnight.
    if host == "www.locomotivclub.it":
        months = "gen feb mar apr mag giu lug ago set ott nov dic".split()
        for card in page.select(".event.type-event"):
            d, m, y = field(card, ".qt-date").lower().split()
            link = card.select_one("h3 a[href]")
            if link:
                yield date(int(y), months.index(m)+1, int(d)), field(card, "h3"), "Locomotiv Club", link["href"]
    elif host == "schokoladen-mitte.de":
        for card in page.select(".event"):
            link = card.select_one('a[href^="#e"]')
            if link and re.fullmatch(r"#e\d{8}", link["href"]):
                yield date.fromisoformat(link["href"][2:]), field(card, "h2"), "Schokoladen", link["href"]
    elif host == "salaelsol.com":
        seen = set()
        for card in page.select(".em-cal-day.eventful"):
            day = date.fromisoformat(card.select_one("[data-date]")["data-date"])
            for item in card.select(".em-cal-event[data-event-url]"):
                url = item["data-event-url"]
                if url not in seen and ("has-end" not in item["class"] or "has-start" in item["class"]):
                    yield day, field(item, "a"), "Sala El Sol", url
                seen.add(url)
    elif host == "thebroadberry.com":
        for card in page.select(".eventWrapper"):
            link = card.select_one('.url[href*="/event/"]')
            venue = field(card, ".venueLink")
            if link and venue:
                stamp = field(card, ".eventMonth")
                day = datetime.strptime(stamp + " " + str(today.year), "%b %d %Y").date()
                if day < today:
                    day = day.replace(year=day.year + 1)
                yield day, field(card, "h2"), venue, link["href"]
    elif host == "www.newfriendsdiy.com":
        for card in page.select('[data-hook="event-list-item"]'):
            link = card.select_one('a[data-hook="ev-rsvp-button"][href]')
            if link and "Toronto, ON" in field(card, '[data-hook="location"]'):
                stamp = field(card, '[data-hook="date"]').split(", ", 2)
                day = datetime.strptime(", ".join(stamp[:2]), "%b %d, %Y").date()
                yield day, field(card, '[data-hook="ev-list-item-title"]'), field(card, '[data-hook="ev-list-item-location"]'), link["href"]
    elif host == "debaser.se":
        months = "januari februari mars april maj juni juli augusti september oktober november december".split()
        for card in page.select(".event-info"):
            link = card.select_one('a[href^="/events/"]')
            parts = field(card, ".event-date-hero").lower().split()
            if link and len(parts) >= 3 and parts[1] in months:
                day = date(int(parts[2]), months.index(parts[1])+1, int(parts[0]))
                title = field(card, ".event-name-hero .h3") + " | " + field(card, ".support")
                yield day, title, field(card, ".b2.aa"), link["href"]


REGIONAL_CALENDARS = {
    "www.locomotivclub.it": ("/eventtype/calendario/", "Locomotiv", ("Bologna", "Italy", 44.507, 11.354)),
    "schokoladen-mitte.de": ("/", "Schokoladen", ("Berlin", "Germany", 52.529, 13.397)),
    "salaelsol.com": ("/agenda/", "Sala El Sol", ("Madrid", "Spain", 40.419, -3.702)),
    "thebroadberry.com": ("/events/", "Broadberry", ("Richmond, VA", "US", 37.54, -77.44)),
    "www.newfriendsdiy.com": ("/local", "New Friends DIY", ("Toronto, ON", "Canada", 43.65, -79.38)),
    "debaser.se": ("/kalender", "Debaser", ("Stockholm", "Sweden", 59.316, 18.031)),
    "www.skeppetgbg.se": ("/?rest_route=/tribe/events/v1/events&per_page=50", "Skeppet", ("Gothenburg", "Sweden", 57.698, 11.929)),
}


def regional_calendar(shows, active, names, domestic, today, host):
    path, label, place = REGIONAL_CALENDARS[host]
    base = "https://" + host + path
    posters = {}
    if host == "www.skeppetgbg.se":
        rows = []
        for e in json.loads(regional_feed(base))["events"]:
            title = unescape(e["title"]).replace("Förband:", "").replace("Support:", "")
            rows.append((date.fromisoformat(e["start_date"][:10]), title, "Skeppet", e["url"]))
            if e.get("image"):
                posters[e["url"]] = e["image"]["url"]
    else:
        rows = list(calendar_rows(host, regional_page(base), today))
    LOG.info("%s: %d calendar rows", label, len(rows))
    for day, title, venue, href in rows:
        day = day.isoformat()
        if not venue or not in_window(day, today):
            continue
        title = re.sub(r"\s*\([^()]*\)", "", title.replace("’", "'"))
        title = re.sub(r"^(sold out|ausverkauft)\s*[:/-]*\s*", "", title, flags=re.I)
        bands = lineup(title.replace(", and ", ", ").replace(" / ", " | "), names) & active.keys()
        if not bands:
            continue
        known = [s for s in shows if s["date"] == day and s["city"] == place[0] and bands.intersection(s["bands"])]
        if len(known) == 1:
            add_link(known[0], "other", label, urljoin(base, href))
            continue
        if not any(len(active[b]) >= 8 and len(active[b].split()) >= 2 for b in bands & domestic) and len(bands) < 2:
            continue
        show = record(shows, day, place, venue, bands, label, urljoin(base, href))
        regional_flyer(show, posters.get(href))


def gigsplay(shows, names, domestic, today):
    months = "januari februari maret april mei juni juli agustus september oktober november desember".split()
    cities = {"Jakarta": (-6.208, 106.845), "Bandung": (-6.917, 107.619), "Malang": (-7.98, 112.63),
              "Surabaya": (-7.257, 112.752), "Yogyakarta": (-7.795, 110.37), "Kediri": (-7.816, 112.012)}
    # Some show announcements are filed as features instead of gigs.
    posts = {}
    for query in ("", "categories=86&"):
        url = "https://gigsplay.com/wp-json/wp/v2/posts?" + query + "per_page=50&_fields=link,date,content,featured_media,title"
        posts.update({p["link"]: p for p in json.loads(regional_feed(url))})
    LOG.info("Gigsplay: %d articles", len(posts))
    for url, post in posts.items():
        page = BeautifulSoup(post["content"]["rendered"], "html.parser")
        text = page.get_text(" ", strip=True)
        room = re.search(r"\b(?:venue|tempat|lokasi)\s*:\s*([^,\n]{2,65}),\s*(" + "|".join(cities) + r")\b", text, re.I)
        dates = set(re.findall(r"\b(\d{1,2})\s+(" + "|".join(months) + r")\s+(20\d\d)\b", text.lower()))
        if not room or len(dates) != 1:
            continue
        d, m, y = dates.pop()
        day = date(int(y), months.index(m)+1, int(d)).isoformat()
        if not in_window(day, today):
            continue
        artists = [name for name, slugs in names.items() if slugs & domestic and len(name) >= 5
                   and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", normalize(text))]
        bands = exact_acts(artists, names, domestic)
        if bands and (GENRE.search(text) or len(bands) >= 2):
            city = room[2].title()
            poster = page.select_one('img[src*="oster"], img[src*="lyer"]')
            show = record(shows, day, (city, "Indonesia", *cities[city]), room[1].strip(), bands, "Gigsplay", url)
            if poster:
                regional_flyer(show, poster["src"])


# Hosts whose listing pages say when an event is cancelled or removed.
CHECKED = {"www.songkick.com", "events.extrachill.com", "soundsliketonight.com", "giggly.uk",
           "tokyo-gig-radar.com", "tiget.net", "gel.now", *GANCIO}


def prune(shows, today, slugs):
    """Drop shows that ended before today and bands without a catalogue page."""
    cutoff = today.isoformat()
    kept = []
    for show in shows:
        if show.get("end_date", show["date"]) < cutoff:
            stats["past"] += 1
            continue
        missing = [b for b in show["bands"] if b not in slugs]
        if missing:
            LOG.warning("Dropping unknown bands %s from %s %s", ", ".join(missing), show["date"], show["venue"])
            show["bands"] = [b for b in show["bands"] if b in slugs]
        if show["bands"]:
            kept.append(show)
    shows[:] = kept


def listing_state(url):
    """Return gone, cancelled or ok for an event page, or None when it cannot be read."""
    host = urlsplit(url).hostname
    blocked = CACHE / ("blocked-" + host)
    if blocked.exists() and time() - blocked.stat().st_mtime < 48 * 3600:
        return None
    sleep(1.2)
    stats["requests"] += 1
    try:
        request = Request(url, headers={"User-Agent": "ScreamoIndex-Gigs/1.0 (+https://chaosis.us/)"})
        with urlopen(request, timeout=25) as response:
            final, body = response.url, response.read()
    except HTTPError as exc:
        if exc.code in (403, 429):
            CACHE.mkdir(parents=True, exist_ok=True)
            blocked.write_text(f"HTTP {exc.code} from {host}")
        return "gone" if exc.code in (404, 410) else None
    except (OSError, ValueError):
        return None
    try:
        events = [e for e in structured(BeautifulSoup(body, "html.parser"))
                  if isinstance(e, dict) and str(e.get("@type")) in {"MusicEvent", "Festival", "Event"}]
    except (ValueError, TypeError, AttributeError):
        events = []
    if any(re.search(r"Cancelled|Postponed", str(e.get("eventStatus", ""))) for e in events):
        return "cancelled"
    # A removed event can redirect to the artist or venue page.
    if not events and urlsplit(final).path.rstrip("/") != urlsplit(url).path.rstrip("/"):
        return "gone"
    return "ok"


def verify_sources(shows, today, check=listing_state):
    # Recheck upcoming listings that their source no longer returned.
    # A cancelled listing removes the show; a removed one drops only that link.
    kept = []
    for show in shows:
        if show.get("end_date", show["date"]) < today.isoformat():
            kept.append(show)
            continue
        cancelled = False
        for src in list(show["src"]):
            url = src["url"]
            if url in listed or urlsplit(url).hostname not in CHECKED:
                continue
            state = check(url)
            if state == "cancelled":
                cancelled = True
                break
            if state == "gone":
                show["src"].remove(src)
        if cancelled or not show["src"]:
            LOG.info("Removing %s show %s %s, %s", "cancelled" if cancelled else "delisted",
                     show["date"], show["venue"], ", ".join(show["bands"]))
            stats["removed"] += 1
            continue
        kept.append(show)
    shows[:] = kept


def order_shows(shows):
    def group(s):
        return s.get("festival"), s["country"], s["date"][:4]
    starts = {}
    for show in shows:
        if show.get("festival"):
            key = group(show)
            starts[key] = min(show["date"], starts.get(key, show["date"]))
    shows.sort(key=lambda s: (starts.get(group(s), s["date"]), s.get("festival", ""),
                              s["date"], s["city"], s.get("order", 0), s["venue"]))


def totals(shows):
    return len(shows), sum(len(x["bands"]) for x in shows), sum(bool(x.get("flyer")) for x in shows)


def run_source(label, shows, func, *args):
    start = monotonic()
    before = totals(shows)
    LOG.info("%s started", label)
    result = None
    try:
        result = func(shows, *args)
    except (OSError, ValueError, KeyError, EOFError, AttributeError, IndexError, TypeError) as exc:
        LOG.warning("%s incomplete: %s", label, exc)
        failures.append(label)
    delta = [a - b for a, b in zip(totals(shows), before)]
    LOG.info("%s %.1fs: %+d gigs, %+d band appearances, %+d flyers", label, monotonic()-start, *delta)
    return result


def main():
    start = monotonic()
    stats.clear()
    failures.clear()
    listed.clear()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    origins = defaultdict(set)
    homes = {}
    active, names = catalogue(origins, homes)
    shows = json.loads(OUTPUT.read_text())
    today = date.today()
    prune(shows, today, set().union(*names.values()))
    LOG.info("%d active bands, %d names/aliases, starting with %d gigs", len(active), len(names), len(shows))
    clean_cities(shows)
    run_source("Songkick", shows, songkick, active, names, today)
    for host in GANCIO:
        run_source(host, shows, gancio, active, names, host, time())
    for area in ("new-york", "los-angeles", "san-francisco", "chicago", "miami", "austin",
                 "nashville", "portland", "denver"):
        run_source("Sounds Like Tonight " + area, shows, genre_events, active, names, today, area)
    for host, path in [("www.punx.co.uk", "/gigs/"), ("www.pieshopdc.com", "/shows"),
                       ("www.dltsgdom.com", "/upcoming-gigs"), ("www.farewellyouth.com", "/line-up/")]:
        run_source(host, shows, local_calendar, active, names, today, host, path)
    run_source("GEL", shows, gel, active, names, today)
    run_source("Tokyo Gig Radar", shows, radar, names, origins["Japan"], today)
    run_source("TIGET", shows, tiget, active, names, origins["Japan"], today)
    run_source("Tokyo Gig Guide", shows, tokyo_guide, names, origins["Japan"], today)
    run_source("ConcertsPunk", shows, concerts_punk, active, names, origins["France"], today)
    run_source("Glazart", shows, glazart, today)
    run_source("Giggly", shows, giggly, active, names, origins["United Kingdom"], today)
    run_source("ZBR", shows, preshow, names, today)
    run_source("Pentas Nasional", shows, pentas, names, origins["Malaysia"], today)
    run_source("Gigsplay", shows, gigsplay, names, origins["Indonesia"], today)
    for host, (_, label, place) in REGIONAL_CALENDARS.items():
        country = "United States" if place[1] == "US" else place[1]
        run_source(label, shows, regional_calendar, active, names, origins[country], today, host)
    run_source("Extra Chill", shows, extra_chill, active, names, homes, today)
    run_source("r5productions.com", shows, r5)
    run_source("Listing check", shows, verify_sources, today)
    clean_cities(shows)
    order_shows(shows)
    rows = [json.dumps(show, ensure_ascii=False) for show in shows]
    content = "[\n  " + ",\n  ".join(rows) + "\n]\n" if rows else "[]\n"
    if OUTPUT.read_text() != content:
        temp = OUTPUT.with_suffix(".tmp")
        temp.write_text(content)
        temp.replace(OUTPUT)
    upcoming = [s for s in shows if s.get("end_date", s["date"]) >= today.isoformat()]
    LOG.info("%d upcoming gigs, %d bands, %d flyers", len(upcoming), len({b for s in upcoming for b in s["bands"]}), totals(upcoming)[2])
    LOG.info("Finished in %.1fs: %d gigs, %d appearances, %d flyers, %d requests, %d cache hits, "
             "%d past and %d cancelled or delisted removed, incomplete: %s",
             monotonic()-start, *totals(shows), stats["requests"], stats["cache"], stats["past"],
             stats["removed"], ", ".join(failures) or "none")
    # The calendar is saved first: other sources' results stay usable.
    if "Songkick" in failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
