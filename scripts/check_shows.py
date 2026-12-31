"""Refresh data/gig.json using PyYAML, beautifulsoup4, Pillow and Tesseract for flyers."""

import csv
import gzip
import json
import logging
import os
import re
import subprocess
import sys
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from html import unescape
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile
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
AU_ARCHIVE = ("https://docs.google.com/spreadsheets/d/e/"
              "2PACX-1vRJQcCBRIyvqUrH0jmWHEh_xiFB3Bz8JNMCgJZ2l13xsz1AP2RDfk0S7xPW8XyArB2cR-Yf2pSwNfeI")
AU_ARCHIVE_LABEL = "Skramz and adjacent band archive"
ARTIST_PATH = re.compile(r"/artists/(\d+-[a-z0-9-]+)")
LOG = logging.getLogger("gigs")
stats = defaultdict(int)
failures = {}
# Listings a source returned as scheduled in this run, by URL.
listed = set()
GANCIO = ("all.askapunk.net", "melbourne.askapunk.net", "chicago.askapunk.net", "montreal.askapunk.net", "toronto.askapunk.net", "offbeat.amsterdam", "keepkarlsruheboring.org", "gancio.cisti.org")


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
    with NamedTemporaryFile(dir=CACHE, delete=False) as tmp:
        tmp.write(data)
    Path(tmp.name).replace(path)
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
    "melbourne.askapunk.net": ("Melbourne", "Australia", "Australia/Melbourne", -37.814, 144.963),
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


def corroborate(shows, events, index, names):
    # Corroboration is event-specific. A single Songkick profile may mix namesakes.
    for event in events:
        loc = event.get("location") or {}
        addr = loc.get("address") or {}
        city, country = addr.get("addressLocality"), addr.get("addressCountry")
        if not event_id(event["url"]) or not event.get("eventStatus", "").endswith("EventScheduled"):
            continue
        if not city or not country or not loc.get("name"):
            continue
        if country in ("US", "Canada") and addr.get("addressRegion"):
            city += ", " + addr["addressRegion"]
        acts = {index[a] for a, name in performers(event) if a in index and index[a] in names.get(name, ())}
        if not acts:
            continue
        venue = slugify(loc["name"]) or normalize(loc["name"])
        for show in shows:
            if (show["date"] == event["startDate"][:10] and show["country"] == country
                    and show["city"] == city_name(country, city) and (slugify(show["venue"]) or normalize(show["venue"])) == venue
                    and acts.intersection(show["bands"]) and not any(s["k"] == "songkick" for s in show["src"])):
                add_link(show, "songkick", "Songkick", SONGKICK + urlsplit(event["url"]).path)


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
    corroborate(shows, events, index, names)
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


def gancio(shows, active, names, host, now, origins=None):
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
        origin = urlsplit(event.get("apUserApId") or base).hostname
        country = CITIES.get(origin, (None, None))[1]
        domestic = (origins or {}).get({"US": "United States", "UK": "United Kingdom"}.get(country, country), set())
        # Two distinct local bands tagged by the organiser can establish the scene.
        local_tags = exact_acts(tags, names, domestic)
        tagged_bill = {b for b in local_tags if len(active[b]) >= 8 and " " in active[b]}
        if not confirmed and not GENRE.search(" ".join([event["title"], *tags])):
            matches = tagged_bill
            if len(matches) < 2:
                continue
        bands = sorted(s for s in matches if len(active[s].split()) >= 2 and len(active[s]) >= 8)
        if not bands:
            continue
        if not show:
            place = event.get("place") or {}
            if origin not in CITIES or not place.get("name"):
                continue
            city, country, zone, lat, lon = CITIES[origin]
            if origin == "melbourne.askapunk.net" and (place.get("address") or "").endswith(", Camberwell"):
                city, lat, lon = "Camberwell", -37.841, 145.081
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
                failures.setdefault("Extra Chill", f"{query!r}: {exc}")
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


def safe_in_a_crowd(shows, allowed, names, today):
    page = regional_page("https://safeinacrowd.com/")
    heading = page.select_one("article .entry-title a[rel=bookmark]")
    if not heading or normalize(heading.get_text(strip=True)) != "upcoming shows":
        raise ValueError("Missing Safe in a Crowd calendar")
    post = heading.find_parent("article")
    published = post.select_one("time.published[datetime]")
    rows = post.select(".entry-content p")
    if not published or not rows:
        raise ValueError("Missing Safe in a Crowd calendar date or rows")
    year = date.fromisoformat(published["datetime"][:10]).year
    places = us_places()
    for row in rows:
        stamp = field(row, "strong")
        if re.fullmatch(r"20\d{2}:", stamp):
            year = int(stamp[:-1])
            continue
        show_date = re.fullmatch(r"\w+, ([A-Za-z]+ \d{1,2})(?:st|nd|rd|th):", stamp)
        if not show_date:
            continue
        detail = row.get_text(" ", strip=True).removeprefix(stamp).strip()
        bill = re.match(r"(.+?) at (.+) in ([^,]+), ([A-Z]{2})(?:\s|$)", detail)
        if not bill or re.search(r"\b(?:cancelled|canceled|postponed)\b", detail[bill.end():], re.I):
            continue
        artists, venue, city, state = bill.groups()
        bands = exact_acts(artists.split(","), names, allowed)
        place = places.get(slugify(city), {}).get(state)
        if not bands or not place:
            continue
        try:
            day = datetime.strptime(f"{year} {show_date[1]}", "%Y %B %d").date().isoformat()
        except ValueError:
            continue
        if in_window(day, today):
            record(shows, day, place, venue, bands, "Safe in a Crowd", heading["href"])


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
        "mubu.ac", "www.glomeda.org", "www.explosiv.at",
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
}


def regional_calendar(shows, active, names, domestic, today, host):
    path, label, place = REGIONAL_CALENDARS[host]
    base = "https://" + host + path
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
        record(shows, day, place, venue, bands, label, urljoin(base, href))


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


def local_places(code):
    regions = json.loads((ROOT / "assets/show-places.json").read_text())["regions"]
    towns = defaultdict(list)
    for country, _, places in regions:
        if country == code:
            for lat, lon, name in places:
                towns[slugify(name)].append((lat, lon))
    return {key: points[0] for key, points in towns.items() if len(points) == 1}


def portaldisc(shows, active, names, domestic, today):
    months = "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split()
    base = "https://www.portaldisc.com"
    towns = local_places("CL")
    cards = regional_page(base + "/lista_eventos").select('.info_responsivo a[href^="/evento/"]')
    if not cards:
        raise ValueError("No PortalDisc listings")
    for card in cards:
        fields = [p.get_text(" ", strip=True) for p in card.select("p")]
        if len(fields) < 3 or ", " not in fields[2]:
            continue
        title, stamp, location = fields[:3]
        venue, city = location.rsplit(", ", 1)
        match = re.search(r"(\d+) de (\w+) (20\d\d)", stamp.lower())
        if not match or match[2] not in months or slugify(city) not in towns:
            continue
        day = date(int(match[3]), months.index(match[2])+1, int(match[1])).isoformat()
        if not in_window(day, today) or re.search(r"cancelado|suspendido", title, re.I):
            continue
        bands = lineup(re.split(r"\s+EN\s+", title, flags=re.I)[0], names) & domestic
        bands = {b for b in bands if len(active[b]) >= 8 and " " in active[b]}
        if not bands:
            continue
        url = base + card["href"]
        detail = regional_page(url)
        credits = [a.parent.get_text(" ", strip=True).split("(VER")[0].strip()
                   for a in detail.select('p a[href^="/artista/"]')]
        bands &= exact_acts(credits, names, domestic)
        if bands and stamp in detail.get_text(" ", strip=True):
            record(shows, day, (city, "Chile", *towns[slugify(city)]), venue, bands, "PortalDisc", url)


def triple_c(shows, active, names, homes, today):
    sitemap = regional_feed("https://triplec.fm/sitemaps/artists.xml").decode()
    keys = set(re.findall(r"<loc>https://triplec\.fm/artist/([\w-]+)</loc>", sitemap))
    if not keys:
        raise ValueError("No Triple C artists")
    towns = local_places("CA")
    for band, name in active.items():
        key = slugify(name)
        if key not in keys or len(names[name]) != 1:
            continue
        page = regional_page("https://triplec.fm/artist/" + key)
        for group in structured(page):
            if group.get("@type") != "MusicGroup" or slugify(group.get("name", "")) != key:
                continue
            # A local screamo profile or a matching artist link distinguishes namesakes.
            home = homes[band][1]
            city = (group.get("foundingLocation") or {}).get("name", "").split(",")[0]
            local = home and slugify(home) == slugify(city) and GENRE.search(group.get("genre") or "")
            if not local:
                data = yaml.safe_load((ROOT / "data/bands" / (band + ".yaml")).read_bytes())
                links = {l["url"].rstrip("/") for l in data.get("links") or [] if l.get("url")}
                if not any(u.rstrip("/") in links for u in group.get("sameAs") or []):
                    continue
            for event in group.get("event") or []:
                loc = event.get("location") or {}
                addr = loc.get("address") or {}
                town = addr.get("addressLocality") or ""
                region = addr.get("addressRegion")
                day = event.get("startDate", "")[:10]
                if (addr.get("addressCountry") != "CA" or not region or slugify(town) not in towns
                        or not in_window(day, today) or not event.get("eventStatus", "").endswith("EventScheduled")
                        or band not in lineup(event.get("name", ""), names)):
                    continue
                place = (f"{town}, {region}", "Canada", *towns[slugify(town)])
                record(shows, day, place, loc.get("name"), {band}, "Triple C", event["url"])


def opendate(shows, names, domestic, today):
    calendar_url = "https://app.opendate.io/c/rediscover-fire-booking-571?layout=iframe"
    cards = regional_page(calendar_url).select('a[href^="https://app.opendate.io/e/"] strong')
    if not cards:
        raise ValueError("No OpenDate listings")
    places = us_places()
    partners = defaultdict(set)
    for card in cards:
        url = card.parent["href"]
        bands = lineup(card.get_text(strip=True), names) & domestic
        if not bands:
            continue
        for e in structured(regional_page(url)):
            if e.get("@type") not in ("Event", "MusicEvent") or not e.get("eventStatus", "").endswith("EventScheduled"):
                continue
            day = e["startDate"][:10]
            loc = e["location"]
            addr = loc["address"]
            place = places.get(slugify(addr["addressLocality"]), {}).get(addr.get("addressRegion"))
            if not place or not in_window(day, today) or not GENRE.search(e.get("description") or ""):
                continue
            acts = [p["name"] for p in e["performer"] if p.get("name")]
            matched = bands & exact_acts(acts, names, domestic)
            if matched:
                record(shows, day, place, loc["name"], matched, "OpenDate", url)
                for band in matched:
                    partners[band].update((day, normalize(a)) for a in acts if band not in names.get(normalize(a), ()))
    return partners


def rumba(shows, active, partners, today):
    # A nearby date with the same touring pair can confirm an otherwise ambiguous artist.
    if not partners:
        return
    sitemap = regional_feed("https://www.columbusrumbacafe.com/tm_events-sitemap.xml").decode()
    for path in re.findall(r"<loc>https://www\.columbusrumbacafe\.com/tm-event/([\w-]+)/</loc>", sitemap):
        for band, pairs in partners.items():
            if not path.startswith(slugify(active[band]) + "-w-"):
                continue
            url = "https://www.columbusrumbacafe.com/tm-event/" + path + "/"
            page = regional_page(url)
            acts = normalize(field(page, ".event-title")).split(" w/ ")
            stamp = field(page, ".tw-event-date")
            if not stamp or len(acts) != 2 or acts[0] != active[band]:
                continue
            day = datetime.strptime(stamp, "%B %d, %Y").date()
            if today <= day <= today + timedelta(days=183) and any(
                    acts[1] == partner and len(partner) >= 8 and abs((day - date.fromisoformat(d)).days) <= 7
                    for d, partner in pairs):
                record(shows, day.isoformat(), ("Columbus, OH", "US", 39.99, -83.01),
                       "Rumba Cafe", {band}, "Rumba Cafe", url)


def east_detail(url):
    key = "east-event-" + slugify(url)
    return BeautifulSoup(fetch(url, key if len(key) <= 180 else sha256(url.encode()).hexdigest()), "html.parser")


def eastern_calendar(shows, names, domestic, today, country):
    russian = country == "Russia"
    label, base, key, path = (
        ("Yandex Afisha", "https://afisha.yandex.ru", "east-ru", "/sitemap/") if russian else
        ("Krajownik", "https://krajownik.pl", "east-pl", "/sitemap/events/")
    )
    index = fetch(base + "/sitemap.xml", key)
    parts = re.findall(r"<loc>" + re.escape(base + path) + r"(\d+)\.xml</loc>", index.decode())
    if not parts:
        raise ValueError(f"No {label} event sitemaps")
    # Afisha's first shard has current concerts. Krajownik appends new IDs to its final shard.
    part = min(parts, key=int) if russian else max(parts, key=int)
    xml = fetch(f"{base}{path}{part}.xml", f"{key}-{part}.xml")
    route = r"(?:moscow|saint-petersburg)/concert" if russian else r"[a-z0-9-]+/wydarzenia"
    urls = re.findall(r"<loc>(" + re.escape(base) + "/" + route + r"/[a-z0-9-]+)</loc>", xml.decode())
    if not urls:
        raise ValueError(f"No {label} listings")
    # Keep punctuation variants only when they point to the same catalogue act.
    by_slug = defaultdict(set)
    for name, ids in names.items():
        by_slug[slugify(name)].update(ids)
    targets = {s: ids for s, ids in by_slug.items() if len(s) >= 6 and len(ids) == 1 and ids & domestic}
    if not targets:
        return
    candidate = re.compile(r"(?:^|-)(?:" + "|".join(targets) + r")(?:-|$)")
    for url in dict.fromkeys(urls):
        if not candidate.search(url.rsplit("/", 1)[1]):
            continue
        page = east_detail(url)
        for event in structured(page):
            if event.get("@type") not in {"Event", "MusicEvent"} or not event.get("eventStatus", "").endswith("EventScheduled"):
                continue
            # Afisha encodes local midnight as 21:00 UTC on the preceding day.
            zone = ZoneInfo("Europe/Moscow" if russian else "Europe/Warsaw")
            start = datetime.fromisoformat(event["startDate"].replace("Z", "+00:00"))
            day = (start.astimezone(zone) if start.tzinfo else start).date().isoformat()
            if not in_window(day, today):
                continue
            slots = re.split(r"\s+(?:w/|[+/&-])\s+|[.;|]\s+", event["name"], flags=re.I)
            acts = {slugify(s) for s in slots} & targets.keys()
            genre = re.search(r"screamo|skramz|emoviolence|скримо|эмо[- ]?вайленс", event.get("description") or "", re.I)
            bands = {slug for act in acts if genre or (len(act) >= 10 and act.count("-") >= 2)
                     for slug in targets[act]}
            if not bands:
                continue
            loc = event["location"]
            addr, geo = loc["address"], loc.get("geo") or {}
            city = addr.get("addressLocality")
            if russian:
                city = {"Москва": "Moscow", "Санкт-Петербург": "Saint Petersburg"}.get(city)
            elif addr.get("addressCountry") != "PL":
                continue
            if city and geo.get("latitude") and geo.get("longitude"):
                place = city, country, round(float(geo["latitude"]), 5), round(float(geo["longitude"]), 5)
                record(shows, day, place, loc["name"], bands, label, url)


def victoire2(shows, names, domestic, today):
    base = "https://www.victoire2.com/"
    page = BeautifulSoup(fetch(base + "programmation/", "east-fr-cal"), "html.parser")
    cards = page.select('h3 a[href^="https://www.victoire2.com/saison_en_cours/"]')
    if not cards:
        raise ValueError("Missing Victoire 2 listings")
    months = "janvier fevrier mars avril mai juin juillet aout septembre octobre novembre decembre".split()
    for card in cards:
        bands = lineup(card.get_text(" ", strip=True), names) & domestic
        if not bands:
            continue
        url = card["href"]
        detail = east_detail(url)
        bands &= lineup(field(detail, "h1"), names)
        title = field(detail, "title")
        match = re.search(r"\b(\d{1,2}) (\w+) (20\d\d)\b", title)
        if not match or not bands or re.search(r"annul[eé]|report[eé]", title, re.I):
            continue
        day = date(int(match[3]), months.index(slugify(match[2])) + 1, int(match[1])).isoformat()
        if in_window(day, today) and re.search(r"screamo|post[- ]hardcore|emoviolence", detail.get_text(" "), re.I):
            record(shows, day, ("Saint-Jean-de-Védas", "France", 43.58, 3.83), "Victoire 2", bands, "Victoire 2", url)


def east_sources(shows, active, names, origins, today):
    run_source("Yandex Afisha", shows, eastern_calendar, names, origins["Russia"], today, "Russia")
    run_source("Krajownik", shows, eastern_calendar, names, origins["Poland"], today, "Poland")
    run_source("Victoire 2", shows, victoire2, names, origins["France"], today)


# The Events Calendar exposes the venue's local start date, including for overnight bills.
WEST_FEEDS = {
    "Glomeda": ("https://www.glomeda.org/index.php/wp-json/tribe/events/v1/events?per_page=50",
                "Italy", {"Civitanova Marche": (43.307, 13.729), "Jesi": (43.523, 13.243),
                          "Fabriano": (43.336, 12.904), "Ancona": (43.616, 13.519), "Fano": (43.844, 13.018)}),
    "Musikbunker": ("https://mubu.ac/wp-json/tribe/events/v1/events?per_page=50",
                    "Germany", {"Aachen": (50.775, 6.084)}),
    "Explosiv": ("https://www.explosiv.at/wp-json/tribe/events/v1/events?per_page=50",
                 "Austria", {"Graz": (47.072, 15.44)}),
    "Skeppet": ("https://www.skeppetgbg.se/?rest_route=/tribe/events/v1/events&per_page=50",
                "Sweden", {"Gothenburg": (57.698, 11.929)}),
}


def west_bands(title, description, active, names, origins, country):
    # Only match names on the bill. Biographies often mention previous bands.
    title = re.sub(r"(?:Förband|Support):\s*", "", title, flags=re.I)
    title = re.sub(r"\s*\([^()]*\)", "", title)
    bands = lineup(title.replace("/", " | ").replace(": ", " | "), names) & active.keys()
    domestic = origins.get(country, set())
    accepted = {b for b in bands & domestic if len(active[b]) >= 8 and len(active[b].split()) >= 2}
    if not GENRE.search(description):
        return accepted
    # Short names need genre evidence beside the name, or a single-act bill.
    for band in bands:
        name = active[band]
        if len(name) >= 5 and normalize(title) == name:
            accepted.add(band)
        elif re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)[^.;]{0,28}\b(?:screamo|skramz|post[ -]?hardcore)\b",
                       normalize(description)):
            accepted.add(band)
    return accepted


def west_feed(shows, active, names, origins, today, label):
    base, country, cities = WEST_FEEDS[label]
    url = base
    page = 1
    while url:
        data = json.loads(regional_feed(url))
        for event in data["events"]:
            day = event["start_date"][:10]
            title = unescape(event["title"])
            venue = event.get("venue") or {}
            if not in_window(day, today) or event.get("status") != "publish" or not isinstance(venue, dict):
                continue
            if re.search(r"\b(cancelled|canceled|abgesagt|annullato|inställt|verschoben|rinviato)\b", title, re.I):
                continue
            city = "Gothenburg" if label == "Skeppet" else venue.get("city")
            if city not in cities:
                continue
            if label == "Glomeda":
                title = re.sub(r"\s+Live\s+@.*", "", title.split(" – ", 1)[-1], flags=re.I)
            text = BeautifulSoup(event.get("description") or "", "html.parser").get_text(" ", strip=True)
            bands = west_bands(title, text, active, names, origins, country)
            if bands:
                room = "Skeppet" if label == "Skeppet" else venue.get("venue")
                show = record(shows, day, (city, country, *cities[city]), room, bands, label, event["url"])
                regional_flyer(show, (event.get("image") or {}).get("url"))
        if not data.get("next_rest_url") or not data["events"]:
            break
        page += 1
        if page > 10:
            raise ValueError(f"{label} exceeded 10 calendar pages")
        url = base + f"&page={page}"


def west_venue(shows, active, names, origins, today, label):
    if label == "Boom Leeds":
        url = "https://boomleeds.com/whats-on"
        place = ("Leeds", "UK", 53.797, -1.571)
        rows = []
        for card in regional_page(url).select('a[href^="/events/"]'):
            stamp = re.search(r"-(\d{4}-\d{2}-\d{2})(?:-\d+)?$", card["href"])
            title = field(card, "div.display")
            if stamp and title:
                rows.append((stamp[1], title, card["href"]))
    else:
        url = "https://www.wagnerverein-jena.de/de/programm/"
        place = ("Jena", "Germany", 50.928, 11.587)
        rows = [(card.select_one("time[datetime]")["datetime"][:10], field(card, ".event-title"),
                 card.select_one("a.more-link[href]")["href"])
                for card in regional_page(url).select("article.tile")
                if field(card, "address") == label and card.select_one("time[datetime]") and card.select_one("a.more-link[href]")]
    if not rows:
        raise ValueError(f"No {label} dates")
    for day, title, path in rows:
        if not in_window(day, today) or not lineup(title, names).intersection(active):
            continue
        link = urljoin(url, path)
        if urlsplit(link).hostname != urlsplit(url).hostname:
            continue
        detail = regional_page(link)
        text = detail.get_text(" ", strip=True).split("You might also like")[0]
        if re.search(r"\b(cancelled|canceled|abgesagt|verschoben)\b", text, re.I):
            continue
        country = "United Kingdom" if place[1] == "UK" else place[1]
        bands = west_bands(title, text, active, names, origins, country)
        if bands:
            record(shows, day, place, label, bands, label, link)


def tour_gaps(shows, active, names, today, label):
    # Fill gaps only where the same artist has multiple nearby dates on a European tour.
    if label == "OM":
        base = "https://omconcerts.be/"
        cards = regional_page(base).select("article.card-item")
    else:
        base = "https://www.inmove.de/index.php?action=2"
        cards = regional_page(base).select(".datestext")
    if not cards:
        raise ValueError(f"No {label} calendar rows")
    months = "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split()
    stops = defaultdict(set)
    for show in shows:
        if show["country"] in {"Germany", "France", "Belgium", "UK", "Netherlands", "Austria", "Czechia", "Poland"}:
            for band in show["bands"]:
                stops[band].add(date.fromisoformat(show["date"]))
    for card in cards:
        if re.search(r"\b(annulé|reporté|abgesagt|verschoben)\b", card.get_text(" ", strip=True), re.I):
            continue
        if label == "OM":
            stamp = field(card, ".infos_concert li").lower().split()
            if len(stamp) != 3 or stamp[1] not in months:
                continue
            day = date(int(stamp[2]), months.index(stamp[1])+1, int(stamp[0].removesuffix("er")))
            title = field(card, ".title").split(": ")[-1]
            link = card.select_one("a.stretched-link[href]")
            venue, place = "OM", ("Seraing", "Belgium", 50.617, 5.51)
        else:
            title = field(card, ".artist")
            room = field(card, "b:not(.eventName)").split(" ->")[0]
            stamp = re.match(r"\d{2}\.\d{2}\.\d{4}", card.get_text(" ", strip=True))
            if not stamp or not room.startswith("Dresden - "):
                continue
            day = datetime.strptime(stamp[0], "%d.%m.%Y").date()
            link = card.select_one("b a[href^='https://city-ticket.de/events/']")
            venue, place = room.split(" - ", 1)[1], ("Dresden", "Germany", 51.05, 13.74)
        if not link or not in_window(day.isoformat(), today):
            continue
        bands = {b for b in lineup(title, names).intersection(active)
                 if len(active[b]) >= 5 and sum(0 < abs((d-day).days) <= 7 for d in stops[b]) >= 2}
        if bands:
            record(shows, day.isoformat(), place, venue, bands, label, urljoin(base, link["href"]))


def eastway_baths(shows, active, names, today):
    base = "https://eventslist.co.uk/london/venues/eastway-baths"
    links = defaultdict(set)
    matches = set()
    for a in regional_page(base).select('a[href^="/london/events/"]'):
        stamp = re.search(r"-(\d{4}-\d{2}-\d{2})(?:-london)?$", a["href"])
        if not stamp or not in_window(stamp[1], today):
            continue
        links[stamp[1]].add(a["href"])
        if any(len(name) >= 8 and f"/{slugify(name)}-eastway-baths-" in a["href"] for name in active.values()):
            matches.add(stamp[1])
    # Artist and festival tickets appear separately. Use the actual day's lineup.
    for day in sorted(matches):
        for path in sorted(links[day]):
            url = urljoin(base, path)
            page = regional_page(url)
            for event in structured(page):
                if event.get("@type") != "MusicEvent" or event.get("startDate", "")[:10] != day:
                    continue
                if event.get("location", {}).get("name") != "Eastway Baths" or not event.get("eventStatus", "").endswith("EventScheduled"):
                    continue
                for p in page.select("p"):
                    text = p.get_text(" ", strip=True)
                    if text.upper().startswith("FEAT. "):
                        bands = lineup(text[6:], names).intersection(active)
                        if len(bands) >= 2:
                            record(shows, day, ("London", "UK", 51.545, -0.02), "Eastway Baths", bands, "EventsList", url)


def vega_news(shows, names, domestic, today):
    base = "https://www.mynewsdesk.com/dk/vega/latest_news"
    for a in regional_page(base).select('a.panel__link[href*="/dk/vega/pressreleases/"]'):
        if not re.search(r"metal|hardcore|screamo|punk", a.parent.parent.get_text(" ", strip=True), re.I):
            continue
        if not a["href"].startswith("https://www.mynewsdesk.com/dk/vega/pressreleases/"):
            continue
        page = regional_page(a["href"])
        dates = {link["href"][-10:] for link in page.select('a[href^="https://vega.dk/"]')
                 if re.search(r"\d{4}-\d{2}-\d{2}$", link["href"])}
        text = page.get_text(" ", strip=True)
        bill = re.search(r"kan du opleve:\s*([^.]+)", text, re.I)
        if not bill or len(dates) != 1 or not GENRE.search(text):
            continue
        day = dates.pop()
        bands = lineup(bill[1].replace(", og ", ", "), names) & domestic
        if bands and in_window(day, today):
            record(shows, day, ("Copenhagen", "Denmark", 55.668, 12.544), "VEGA", bands, "VEGA", a["href"])


def west_sources(shows, active, names, origins, today):
    for label in ("OM", "In Move"):
        run_source(label, shows, tour_gaps, active, names, today, label)
    run_source("EventsList", shows, eastway_baths, active, names, today)
    run_source("VEGA", shows, vega_news, names, origins.get("Denmark", set()), today)
    for label in WEST_FEEDS:
        run_source(label, shows, west_feed, active, names, origins, today, label)
    for label in ("Boom Leeds", "Café Wagner"):
        run_source(label, shows, west_venue, active, names, origins, today, label)


def nightflow(shows, active, names, domestic, today):
    index = regional_feed("https://nightflow.kr/sitemap.xml").decode()
    urls = re.findall(r"<loc>(https://nightflow\.kr/events/(\d{4}-\d\d-\d\d)/[\w-]+)</loc>", index)
    if not urls:
        raise ValueError("Missing Nightflow events")
    keys = [slugify(active[s]) for s in domestic if len(slugify(active[s])) >= 5]
    for url, day in urls:
        if not in_window(day, today) or not any(f"-{k}-" in "-" + url.split("/")[-1] + "-" for k in keys):
            continue
        for event in structured(regional_page(url)):
            if (event.get("@type") != "MusicEvent" or event.get("startDate", "")[:10] != day
                    or not event.get("eventStatus", "").endswith("EventScheduled")):
                continue
            loc = event["location"]
            if loc["address"].get("addressLocality") != "서울":
                continue
            bands = exact_acts([p["name"] for p in event.get("performer", [])], names, domestic)
            record(shows, day, ("Seoul", "South Korea", 37.566, 126.978), loc["name"], bands, "Nightflow", url)


AU_CITIES = {"Brisbane": (-27.470, 153.025), "Sydney": (-33.869, 151.209),
              "Melbourne": (-37.814, 144.963), "Adelaide": (-34.929, 138.601),
              "Perth": (-31.952, 115.861), "Canberra": (-35.281, 149.130),
              "Newcastle": (-32.929, 151.781), "Gold Coast": (-28.016, 153.400),
              "Wollongong": (-34.424, 150.893), "Hobart": (-42.882, 147.327),
              "Darwin": (-12.463, 130.846), "Nambour": (-26.626, 152.959),
              "Frankston": (-38.145, 145.122), "Belgrave": (-37.910, 145.355),
              "Woy Woy": (-33.485, 151.324), "Port Kembla": (-34.478, 150.900),
              "Camberwell": (-37.841, 145.081)}
AU_ARCHIVE_VENUES = {
    ("melbourne", "boroondara scout hall"): ("camberwell", "Boroondara District Scouts Hall"),
}


def australian_archive_rows(gid, columns):
    data = regional_feed(f"{AU_ARCHIVE}/pub?gid={gid}&single=true&output=csv")
    reader = csv.DictReader(StringIO(data.decode("utf-8-sig"), newline=""))
    if not set(columns).issubset(reader.fieldnames or ()):
        raise ValueError(f"Unexpected Australian archive columns for tab {gid}")
    return [{column: (row.get(column) or "").strip() for column in columns} for row in reader]


def australian_archive(shows, names, domestic, today):
    gigs = australian_archive_rows(300002002, ("Headliner", "Supports", "City", "Venue", "Date", "info link"))
    venues = defaultdict(set)
    for row in australian_archive_rows(956146563, ("name", "location_city")):
        if row["name"] and row["location_city"]:
            venues[normalize(row["name"])].add(normalize(row["location_city"]))
    cities = {normalize(city): city for city in AU_CITIES}
    aliases = defaultdict(set)
    apostrophes = str.maketrans({"’": "'", "‘": "'"})
    for name, slugs in names.items():
        aliases[normalize(name.translate(apostrophes))].update(slugs)
    for row in gigs:
        try:
            day = datetime.strptime(row["Date"], "%d/%m/%Y").date().isoformat()
        except ValueError:
            continue
        if not in_window(day, today):
            continue
        venue = row["Venue"]
        place = normalize(row["City"])
        place, venue = AU_ARCHIVE_VENUES.get((place, normalize(venue)), (place, venue))
        if not place:
            options = venues[normalize(venue)]
            if len(options) == 1:
                place = next(iter(options))
        city = cities.get(place)
        url = row["info link"]
        if not city or not url.startswith("https://") or not urlsplit(url).hostname:
            continue
        if normalize(venue) in {"", "dm for location", "secret location", "tba"}:
            venue = "TBA"
        artists = [row["Headliner"], *re.split(r"[,;\n]+", row["Supports"])]
        bands = exact_acts([artist.translate(apostrophes) for artist in artists], aliases, domestic)
        record(shows, day, (city, "Australia", *AU_CITIES[city]), venue, bands, AU_ARCHIVE_LABEL, url)


AU_VENUE_CALENDARS = (
    ("https://theoldbar.oztix.com.au/", "The Old Bar", "Melbourne"),
    ("https://thetotehotel.oztix.com.au/", "The Tote", "Melbourne"),
    ("https://theworkersclub.oztix.com.au/", "The Workers Club", "Melbourne"),
    ("https://bergybandroom.oztix.com.au/", "Bergy Bandroom", "Melbourne"),
    ("https://lynottslounge.oztix.com.au/", "Lynott's Lounge", "Perth"),
)
AU_SQUARESPACE_CALENDARS = (
    ("https://nighthawksbar.com.au/allgigs", "Nighthawks", "Melbourne"),
    ("https://www.loudmouthrecords.com.au/perth-gig-guide", "Loudmouth Records", "Perth"),
)


def australian_billing(title, names, domestic):
    if re.search(r"\b(?:cancelled|canceled|postponed|tribute)\b", title, re.I):
        return set()
    slots = re.split(r"[,;|]|\s+(?:[&+/x]|with|w/[ -]?|ft\.|feat\.)\s+", title, flags=re.I)
    return exact_acts([title, *slots], names, domestic)


def australian_venue(shows, names, domestic, today, url, label, city):
    cards = regional_page(url).select(".event[itemscope]")
    if not cards:
        raise ValueError(f"Missing event cards for {label}")
    for card in cards:
        link = card.select_one('.tsEventNameHeader a[href*="Event="]')
        stamp = field(card, ".tsEventDate")
        if not link or not re.fullmatch(r"\d{1,2} [A-Za-z]+ \d{4}", stamp):
            continue
        day = datetime.strptime(stamp, "%d %B %Y").date().isoformat()
        if not in_window(day, today):
            continue
        bands = australian_billing(link.get_text(" ", strip=True), names, domestic)
        venue = field(card, '.tsVenue [itemprop="name"]')
        record(shows, day, (city, "Australia", *AU_CITIES[city]), venue, bands, label, urljoin(url, link["href"]))


def australian_squarespace(shows, names, domestic, today, url, label, city):
    cards = regional_page(url).select("article.eventlist-event--upcoming")
    if not cards:
        raise ValueError(f"Missing event cards for {label}")
    for card in cards:
        link = card.select_one("a.eventlist-title-link[href]")
        stamp = card.select_one("time.event-date[datetime]")
        if not link or not stamp:
            continue
        try:
            day = date.fromisoformat(stamp["datetime"]).isoformat()
        except ValueError:
            continue
        if not in_window(day, today):
            continue
        bands = australian_billing(link.get_text(" ", strip=True), names, domestic)
        venue = field(card, ".eventlist-meta-address").removesuffix("(map)").strip()
        record(shows, day, (city, "Australia", *AU_CITIES[city]), venue, bands, label, urljoin(url, link["href"]))


def australian_tours(shows, names, domestic, today):

    def artists(text):
        text = re.sub(r"^(?:with |ft\. )(?:special guests? )?", "", text, flags=re.I)
        return exact_acts(re.split(r",|\s+[&+/]\s+", text), names, domestic)

    base = "https://www.destroyalllines.com"
    links = regional_page(base + "/tours").select('a.link-block[href^="/tours/"]')
    if not links:
        raise ValueError("Missing Destroy All Lines tours")
    for link in links:
        start = field(link, ".tour-daterange.hidden")
        if not re.fullmatch(r"\d{1,2} [A-Za-z]+ \d{4}", start):
            continue
        if datetime.strptime(start, "%d %B %Y").date() > today + timedelta(days=183):
            continue
        url = base + link["href"]
        # Support acts appear on the tour detail page only. Reuse this across runs.
        page = BeautifulSoup(regional_feed(url, ttl=168), "html.parser")
        support = artists(field(page, ".supported-by")) | artists(field(page, ".tour-title"))
        for card in page.select(".date-item"):
            # A separate festival appearance by the headliner has its own lineup.
            if card.find_parent(class_="appearing-section"):
                continue
            city = field(card, ".showname-block > .show-name")
            venue = field(card, ".venue-block .show-name")
            when = field(card, ".date-header + .date-header")
            if city not in AU_CITIES or not re.fullmatch(r"\d{1,2} [A-Za-z]+ \d{4}", when):
                continue
            day = datetime.strptime(when, "%d %B %Y").date().isoformat()
            bands = support | artists(field(card, ".support"))
            if bands and in_window(day, today):
                record(shows, day, (city, "Australia", *AU_CITIES[city]), venue, bands, "Destroy All Lines", url)


def tokyo_clubs(shows, names, domestic, today, venue):
    month = today.replace(day=1)
    while month <= today + timedelta(days=183):
        if venue == "WWW":
            page = regional_page(f"https://www-shibuya.jp/schedule/{month:%Y%m}.php")
            for card in page.select("article.column[data-place]"):
                bands = exact_acts(re.split(r"\s+/\s+", field(card, "h3.title")), names, domestic)
                if not bands:
                    continue
                day = month.replace(day=int(field(card, ".day"))).isoformat()
                url = card.select_one("a.pageLink")["href"]
                if in_window(day, today):
                    record(shows, day, TOKYO["shibuya"], field(card, ".placeLabel"), bands, "Shibuya WWW", url)
        elif venue == "ANTIKNOCK":
            page = regional_page(f"https://www.antiknock.net/schedule/{month:%Y/%m}")
            for card in page.select("a.pickup_link[href]"):
                match = re.fullmatch(r"https://www\.antiknock\.net/schedule/(\d{8})[a-z]*/", card["href"])
                if not match:
                    continue
                day = datetime.strptime(match[1], "%Y%m%d").date().isoformat()
                if not in_window(day, today) or not exact_acts(field(card, ".pickup_sub").split(" / "), names, domestic):
                    continue
                detail = regional_page(card["href"])
                bands = exact_acts([s for p in detail.select(".artist p") for s in p.stripped_strings], names, domestic)
                record(shows, day, TOKYO["shinjuku"], venue, bands, venue, card["href"])
            if not page.select_one("a[rel=next]"):
                break
        else:
            base = "https://www.loft-prj.co.jp/schedule/loft/schedule"
            page = regional_page(f"{base}?scheduleyear={month.year}&schedulemonth={month.month}")
            for card in page.select('a.js-cursor-elm[href]'):
                if not card["href"].startswith(base + "/") or not card.select_one("time .year"):
                    continue
                day = "-".join(field(card, "time ." + k).zfill(2) for k in ("year", "month", "day"))
                if not in_window(day, today):
                    continue
                acts = [li.get_text(strip=True) for li in card.select(".artist_tag li")]
                if re.search("and more", " ".join(acts), re.I):
                    detail = regional_page(card["href"])
                    acts.extend(s for p in detail.select(".entry p") for s in p.stripped_strings)
                bands = exact_acts(acts, names, domestic)
                record(shows, day, TOKYO["shinjuku"], venue, bands, venue, card["href"])
        month = (month + timedelta(days=32)).replace(day=1)


def moonstep(shows, names, domestic, today):
    feed = json.loads(regional_feed("https://nakano-dynamite.com/moonstep/wp-json/tribe/events/v1/events?per_page=50"))
    for event in feed["events"]:
        day = event["start_date"][:10]
        if not in_window(day, today) or event.get("status") != "publish":
            continue
        description = BeautifulSoup(event["description"], "html.parser")
        acts = [artist for line in description.get_text("\n").splitlines() for artist in line.split(" / ")]
        bands = exact_acts(acts, names, domestic)
        record(shows, day, ("Tokyo", "Japan", 35.700, 139.665), "MOONSTEP", bands, "Nakano Moonstep", event["url"])


def osaka_pangea(shows, names, domestic, today):
    page = regional_page("https://livepangea.com/schedule")
    cards = page.select(".eo-events > .container-fluid")
    if not cards:
        raise ValueError("Missing Live House Pangea listings")
    for card in cards:
        acts = [artist for line in card.stripped_strings for artist in line.split(" / ")]
        bands = exact_acts(acts, names, domestic)
        link = card.select_one('h4 a[href^="https://livepangea.com/live/"]')
        if not bands or not link:
            continue
        # The calendar only gives month and day. The event page includes the year.
        detail = regional_page(link["href"])
        day = datetime.strptime(field(detail, ".live_mom") + field(detail, ".live_day"), "%Y/%m/%d").date().isoformat()
        if in_window(day, today):
            venue = field(card, "h4").strip('"') if card.select_one(".event_multi-venue") else "Live House Pangea"
            record(shows, day, ("Osaka", "Japan", 34.672, 135.498), venue, bands, "Live House Pangea", link["href"])


def asia_sources(shows, active, names, origins, today):
    run_source("Nakano Moonstep", shows, moonstep, names, origins["Japan"], today)
    run_source("Live House Pangea", shows, osaka_pangea, names, origins["Japan"], today)
    run_source("Nightflow", shows, nightflow, active, names, origins["South Korea"], today)
    for venue in ("WWW", "ANTIKNOCK", "Shinjuku LOFT"):
        run_source(venue, shows, tokyo_clubs, names, origins["Japan"], today, venue)
    run_source("Destroy All Lines", shows, australian_tours, names, origins["Australia"], today)
    run_source(AU_ARCHIVE_LABEL, shows, australian_archive, names, origins["Australia"], today)
    for url, label, city in AU_VENUE_CALENDARS:
        run_source(label, shows, australian_venue, names, origins["Australia"], today, url, label, city)
    for url, label, city in AU_SQUARESPACE_CALENDARS:
        run_source(label, shows, australian_squarespace, names, origins["Australia"], today, url, label, city)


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
        failures.setdefault(label, str(exc) or type(exc).__name__)
    delta = [a - b for a, b in zip(totals(shows), before)]
    LOG.info("%s %.1fs: %+d gigs, %+d band appearances, %+d flyers", label, monotonic()-start, *delta)
    return result


def gig_summary(original, shows):
    # Sources edit existing rows in place. Keep their identity across sorting and removals.
    before = {id(row): saved for row, saved in original}
    added = sum(id(row) not in before for row in shows)
    updated = sum(id(row) in before and row != before[id(row)] for row in shows)
    removed = len(before) + added - len(shows)
    lines = [f"**Gigs** {added} added, {updated} updated, {removed} removed."]
    if failures:
        lines.extend(["", "Failed sources", ""])
        for label, error in failures.items():
            lines.append(f"    {label}: {' '.join(error.split())[:240]}")
    return "\n".join(lines)


def main():
    start = monotonic()
    stats.clear()
    failures.clear()
    listed.clear()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    origins = defaultdict(set)
    homes = {}
    active, names = catalogue(origins, homes)
    raw = OUTPUT.read_text()
    shows = json.loads(raw)
    original = [(row, deepcopy(row)) for row in shows]
    today = date.today()
    prune(shows, today, set().union(*names.values()))
    LOG.info("%d active bands, %d names/aliases, starting with %d gigs", len(active), len(names), len(shows))
    clean_cities(shows)
    for host in GANCIO:
        run_source(host, shows, gancio, active, names, host, time(), origins)
    for area in ("new-york", "los-angeles", "san-francisco", "chicago", "miami", "austin",
                 "nashville", "portland", "denver"):
        run_source("Sounds Like Tonight " + area, shows, genre_events, active, names, today, area)
    for host, path in [("www.punx.co.uk", "/gigs/"), ("www.pieshopdc.com", "/shows"),
                       ("www.dltsgdom.com", "/upcoming-gigs"), ("www.farewellyouth.com", "/line-up/")]:
        run_source(host, shows, local_calendar, active, names, today, host, path)
    run_source("GEL", shows, gel, active, names, today)
    run_source("Safe in a Crowd", shows, safe_in_a_crowd, active.keys(), names, today)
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
    run_source("PortalDisc", shows, portaldisc, active, names, origins["Chile"], today)
    run_source("Triple C", shows, triple_c, active, names, homes, today)
    partners = run_source("OpenDate", shows, opendate, names, origins["United States"], today)
    run_source("Rumba Cafe", shows, rumba, active, partners, today)
    west_sources(shows, active, names, origins, today)
    east_sources(shows, active, names, origins, today)
    asia_sources(shows, active, names, origins, today)
    run_source("Songkick", shows, songkick, active, names, today)
    # Resolve local bills before cross-checking support acts and ambiguous names.
    run_source("Extra Chill", shows, extra_chill, active, names, homes, today)
    run_source("r5productions.com", shows, r5)
    run_source("Listing check", shows, verify_sources, today)
    clean_cities(shows)
    order_shows(shows)
    rows = [json.dumps(show, ensure_ascii=False) for show in shows]
    content = "[\n  " + ",\n  ".join(rows) + "\n]\n" if rows else "[]\n"
    if raw != content:
        temp = OUTPUT.with_suffix(".tmp")
        temp.write_text(content)
        temp.replace(OUTPUT)
    upcoming = [s for s in shows if s.get("end_date", s["date"]) >= today.isoformat()]
    LOG.info("%d upcoming gigs, %d bands, %d flyers", len(upcoming), len({b for s in upcoming for b in s["bands"]}), totals(upcoming)[2])
    LOG.info("Finished in %.1fs: %d gigs, %d appearances, %d flyers, %d requests, %d cache hits, "
             "%d past and %d cancelled or delisted removed, incomplete: %s",
             monotonic()-start, *totals(shows), stats["requests"], stats["cache"], stats["past"],
             stats["removed"], ", ".join(failures) or "none")
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as out:
            print(gig_summary(original, shows), file=out)
    # The calendar is saved first: other sources' results stay usable.
    if "Songkick" in failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
