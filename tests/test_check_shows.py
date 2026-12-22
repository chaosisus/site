import gzip
import json
import unittest
from copy import deepcopy
from datetime import date, timedelta
from unittest.mock import patch

from scripts import check_shows as gigs


class CheckShows(unittest.TestCase):
    def setUp(self):
        self.today = date(2027, 1, 8)
        self.names = {"example band": {"example"}, "support act": {"support"}, "silk": {"silk"}}
        self.ids = {"123-example-band": "example"}
        self.event = {
            "@type": "MusicEvent", "startDate": self.today.isoformat(),
            "eventStatus": "https://schema.org/EventScheduled",
            "location": {"address": {"addressLocality": "Paris", "addressCountry": "France"},
                         "geo": {"latitude": 48.8, "longitude": 2.4}, "name": "Alhambra"},
            "url": gigs.SONGKICK + "/concerts/1234-example-at-alhambra?utm_medium=html",
            "performer": [self.act("123-example-band", "Example Band")],
        }
        self.show = {"date": "2027-01-08", "city": "Paris", "country": "France", "venue": "Alhambra",
                     "bands": ["example"], "flyer": "original.jpg",
                     "src": [{"k": "songkick", "url": gigs.SONGKICK + "/concerts/1234-old-title"}]}

    def act(self, artist, name):
        return {"sameAs": gigs.SONGKICK + "/artists/" + artist + "?x=1", "name": name}

    def test_calendar_and_duplicate(self):
        html = ('<link rel="canonical" href="/artists/123-example-band/calendar">'
                f'<div class="upcoming"><script type="application/ld+json">{json.dumps([self.event])}</script></div>')
        events = gigs.calendar("123-example-band", html)
        self.assertEqual(events, [self.event])
        with self.assertRaises(ValueError):
            gigs.calendar("124-another", html)
        shows = []
        for _ in range(2):
            gigs.merge(shows, events, self.ids, self.names, self.today)
        self.assertEqual(len(shows), 1)
        self.assertEqual(shows[0]["bands"], ["example"])
        self.assertEqual(shows[0]["city"], "Paris")

    def test_recovers_id_from_existing_date_and_event(self):
        ids = gigs.confirmed_ids([self.show], self.names, [self.event])
        self.assertEqual(ids, self.ids)
        gigs.merge([self.show], [self.event], ids, self.names, self.today)
        self.assertEqual(self.show["flyer"], "original.jpg")
        self.assertEqual(gigs.confirmed_ids([self.show], self.names, []), ids)

    def test_ambiguous_names_conflicts_and_wrong_date(self):
        other = deepcopy(self.event)
        other["performer"] = [self.act("999-example-band", "example band")]
        self.assertFalse(gigs.confirmed_ids([self.show], self.names, [self.event, other]))
        other["startDate"] = "2027-01-09"
        self.assertFalse(gigs.confirmed_ids([self.show], self.names, [other]))
        self.names["example band"].add("namesake")
        self.assertFalse(gigs.confirmed_ids([self.show], self.names, [self.event]))

    def test_full_catalogue_index_excludes_ambiguous_names(self):
        index = b"<loc>https://www.songkick.com/sitemap/artists.0.xml.gz</loc>"
        data = gzip.compress(b"".join(b"<loc>https://www.songkick.com/artists/" + a + b"</loc>"
                                      for a in [b"123-example-band", b"42-silk", b"43-silk"]))
        with patch.object(gigs, "fetch", side_effect=[index, data]):
            self.assertEqual(gigs.artist_index({"example": "example band", "silk": "silk"}, self.names), self.ids)

    def test_festival_needs_exact_bill_and_search(self):
        url = gigs.SONGKICK + "/festivals/22-test/id/3344-test"
        self.event["performer"] = [self.act("5-support-act", "Support Act"), self.act("6-silk", "Silk")]
        self.event["url"] = url
        search = {"5-support-act": "support", "6-silk": "silk"}
        gigs.discover(self.ids, self.names, [self.show], [self.event], search)
        self.assertEqual(len(self.ids), 1)
        self.show["src"][0]["url"] = url
        gigs.discover(self.ids, self.names, [self.show], [self.event], search)
        self.assertEqual(self.ids, {"123-example-band": "example", "5-support-act": "support"})

    def test_shared_tour_requires_two_dates(self):
        self.event["performer"].append(self.act("5-support-act", "Support Act"))
        gigs.discover(self.ids, self.names, [], [self.event, self.event], {})
        self.assertEqual(len(self.ids), 1)
        other = dict(self.event, startDate="2027-01-09", url=gigs.SONGKICK + "/concerts/3333")
        gigs.discover(self.ids, self.names, [], [self.event, other], {})
        self.assertEqual(self.ids["5-support-act"], "support")

    def test_wrong_artist_and_out_of_window(self):
        events = [dict(self.event, performer=[self.act("999-example-band", "Example Band")]),
                  dict(self.event, eventStatus="https://schema.org/EventCancelled"),
                  dict(self.event, startDate="2028-01-01"), dict(self.event, startDate="2026-01-01")]
        shows = []
        gigs.merge(shows, events, self.ids, self.names, self.today)
        self.assertFalse(shows)

    def test_group_only_explicit_festival_and_sort_same_day(self):
        fest = dict(self.show, festival="New Harmony")
        rows = [dict(fest, date="2027-01-09", order=2, venue="A"),
                dict(fest, date="2027-01-09", order=1, venue="Z"),
                dict(self.show, date="2027-01-09", city="Berlin"),
                dict(fest, date="2027-01-10"), fest]
        gigs.order_shows(rows)
        self.assertEqual([x.get("festival") for x in rows], ["New Harmony"] * 4 + [None])
        self.assertEqual([x["venue"] for x in rows[1:3]], ["Z", "A"])

    def test_gancio_preserves_local_date_and_rejects_namesake(self):
        timestamp = 1799452800
        event = {"start_datetime": timestamp, "slug": "event", "title": "Example Band + Silk",
                 "place": {"name": "Room", "address": "Chicago, IL"}, "tags": ["screamo"],
                 "apUserApId": "https://chicago.askapunk.net/federation/u/relay"}
        shows = []
        active = {"example": "example band", "silk": "silk"}
        with patch.object(gigs, "fetch", return_value=json.dumps([event])):
            for _ in range(2):
                gigs.gancio(shows, active, self.names, "all.askapunk.net", timestamp-1)
        self.assertEqual(len(shows), 1)
        self.assertEqual(shows[0]["date"], "2027-01-08")
        self.assertEqual(shows[0]["bands"], ["example"])

    def test_city_labels_keep_coordinates_and_state(self):
        rows = [dict(country="Colombia", city="Bogota", lat=4.63),
                dict(country="Colombia", city="Bogotá", lat=4.71),
                dict(country="US", city="Bogota, NJ", lat=40.88),
                dict(country="US", city="Manhattan, NY", lat=40.72)]
        gigs.clean_cities(rows)
        self.assertEqual([s["city"] for s in rows], ["Bogotá", "Bogotá", "Bogota, NJ", "New York, NY"])
        self.assertEqual([s["lat"] for s in rows], [4.63, 4.71, 40.88, 40.72])

    def test_single_name_artist_id_does_not_confirm_unrelated_bills(self):
        event = dict(self.event, performer=[self.act("456-silk", "Silk")])
        rows = []
        gigs.merge(rows, [event], {"456-silk": "silk"}, self.names, self.today)
        self.assertEqual(rows, [])

    def test_local_show_time_precedes_utc_midnight(self):
        url = "https://soundsliketonight.com/show/new-york-2027-01-08-room"
        event = dict(self.event, startDate="2027-01-09T02:00:00Z",
                     location={"name": "Room", "address": {"addressCountry": "US",
                               "addressRegion": "NY", "addressLocality": "New York"}})
        feed = {"@type": "ItemList", "itemListElement": [{"url": url}]}
        pages = [f'<script type="application/ld+json">{json.dumps(obj)}</script>' for obj in [feed, event]]
        shows = []
        with patch.object(gigs, "fetch", side_effect=pages):
            gigs.genre_events(shows, {"example": "example band"}, self.names, self.today, "new-york")
        self.assertEqual(shows[0]["date"], "2027-01-08")

    def test_preshow_across_cities_stays_with_festival(self):
        first = dict(self.show, city="Victoria, BC", country="Canada", festival="Festival")
        second = dict(first, city="Vancouver, BC", date="2027-01-09")
        rows = [second, self.show, first]
        gigs.order_shows(rows)
        self.assertEqual(rows, [self.show, first, second])

    def test_daily_bill_corrects_weekend_start(self):
        shows = [dict(self.show, city="London", country="UK", venue="Room",
                      src=[dict(label="PUNX UK", url="https://www.punx.co.uk/gigs/winter-fest-2027/")])]
        calendar = '<h1>Room</h1><a href="/events/99"><h3>Winter Fest | Day 2</h3></a>'
        bill = '<h1>Screamo</h1><p>Saturday, January 9, 2027 · 2 PM</p><a href="/artists/22">Example Band</a>'
        with patch.object(gigs, "fetch", side_effect=[calendar, bill] * 2):
            for _ in range(2):
                gigs.gel(shows, {"example": "example band"}, self.names, self.today)
        self.assertEqual(len(shows), 1)
        self.assertEqual(shows[0]["date"], "2027-01-09")
        self.assertEqual(shows[0]["festival"], "Winter Fest")

    def test_radar_checks_local_identity_and_flyer_fragment(self):
        index = """<a href="/bands/example/"><b class="item-title">Example Band</b><i class="item-count">1 upcoming</i></a>
                   <a href="/bands/silk/"><b class="item-title">Silk</b><i class="item-count">2 upcoming</i></a>"""
        card = '<article class="show-card" data-date="2027-01-08"><h3><a href="/shows/1/">Show</a></h3></article>'
        event = dict(self.event, location={"name": "Room", "address": {"addressLocality": "Kichijoji"}})
        detail = (f'<script type="application/ld+json">{json.dumps(event)}</script>'
                  '<a href="http://warp.rinky.info/month#event">Venue event details</a>')
        venue = '<meta property="og:image" content="wrong"><div id="event"><img src="https://warp.rinky.info/gig.jpg"></div>'
        shows = []
        with patch.object(gigs, "fetch", side_effect=[index, card, detail, venue]), patch.object(gigs, "regional_flyer") as flyer:
            gigs.radar(shows, self.names, {"example"}, self.today)
        self.assertEqual(shows[0]["city"], "Musashino")
        self.assertEqual(shows[0]["bands"], ["example"])
        flyer.assert_called_once_with(shows[0], "https://warp.rinky.info/gig.jpg")

    def test_tiget_merges_local_venue_name_and_skips_stream(self):
        show = dict(self.show, city="Tokyo", country="Japan", venue="Room", src=[])
        index = '<a href="/events/1">Example Band</a><a href="/events/2">Example Band</a>'
        def listing(place):
            event = dict(self.event, location=place)
            return ('<a href="/performers/1">Example Band</a>'
                    f'<script type="application/ld+json">{json.dumps(event)}</script>')
        pages = [index, listing({"name": "新宿Room", "address": {"addressLocality": "新宿区"}}),
                 listing({"name": "", "address": {}})]
        rows = [show]
        with patch.object(gigs, "fetch", side_effect=pages):
            gigs.tiget(rows, {"example": "example band"}, self.names, {"example"}, self.today)
        self.assertEqual(len(rows), 1)
        self.assertEqual(show["venue"], "Room")
        self.assertEqual([x["url"] for x in show["src"]], ["https://tiget.net/events/1"])

    def test_french_map_checks_bill_and_event_page(self):
        title = "Example Band @ Alhambra"
        entries = [[48.8, 2.4, title, "/2027-01-08-example-123"],
                   [48.8, 2.4, "Unrelated @ Alhambra", "/2027-01-09-unrelated-124"]]
        for status in ("EventScheduled", "EventCancelled"):
            event = dict(self.event, name=title, eventStatus="https://schema.org/" + status)
            page = '<script type="application/ld+json">' + json.dumps(event) + '</script>'
            rows = [deepcopy(self.show)]
            with patch.object(gigs, "fetch", side_effect=[json.dumps(entries).encode(), page.encode()]) as fetch:
                gigs.concerts_punk(rows, {"example": "example band"}, self.names, {"example"}, self.today)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(len(rows), 1)
            if status == "EventScheduled":
                self.assertEqual(rows[0]["src"][-1]["label"], "ConcertsPunk")
            else:
                self.assertEqual(rows, [self.show])

    def test_giggly_filters_tour_names_and_venue_conflicts(self):
        index = b"<loc>https://giggly.uk/sitemaps/events-1.xml</loc>"
        links = b"<loc>https://giggly.uk/events/example-band-london-08-01-2027</loc>"
        rows = [dict(self.show, country="UK", city="London", src=[])]
        event = dict(self.event, startDate="2027-01-08T19:00:00Z",
                     location={"name": "New Room", "address": {"addressCountry": "GB", "addressLocality": "London"},
                               "geo": {"latitude": 51.5, "longitude": -0.1}})
        for artist in ("Unrelated", "Example Band"):
            event.update(name=artist, performer=[{"name": artist}])
            page = f'<script type="application/ld+json">{json.dumps(event)}</script>'
            with patch.object(gigs, "fetch", side_effect=[index, links, page]):
                gigs.giggly(rows, {"example": "example band"}, self.names, {"example"}, self.today)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["src"], [])

    def test_pentas_local_midnight_and_colon(self):
        xml = b"<loc>https://pentasnasional.com/promoter/events/event</loc>"
        html = ('<time datetime="2027-01-07T17:00:00.000Z"></time><dt>Location</dt><dd>PBKL</dd>'
                '<div><h2>Lineup:</h2><ul><li>Example Band</li></ul></div>')
        rows = []
        with patch.object(gigs, "fetch", side_effect=[xml, html]):
            gigs.pentas(rows, self.names, {"example"}, self.today)
        self.assertEqual(rows[0]["date"], "2027-01-08")
        self.assertEqual(rows[0]["city"], "Kuala Lumpur")

    def test_gigsplay_uses_event_date_across_duplicate_posts(self):
        item = {"link": "https://gigsplay.com/show", "date": "2026-12-01",
                "content": {"rendered": "Example Band screamo. VENUE: Room, Jakarta. WAKTU: 8 Januari 2027"}}
        rows = []
        with patch.object(gigs, "fetch", return_value=json.dumps([item])):
            gigs.gigsplay(rows, self.names, {"example"}, self.today)
        self.assertEqual([(x["date"], x["venue"]) for x in rows], [("2027-01-08", "Room")])

    def test_skeppet_support_act_and_local_date(self):
        listing = {"title": "Headline | Förband: Example Band", "start_date": "2027-01-08 20:00:00",
                   "url": "https://www.skeppetgbg.se/show"}
        rows = []
        with patch.object(gigs, "fetch", return_value=json.dumps({"events": [listing]})):
            gigs.regional_calendar(rows, {"example": "example band"}, self.names, {"example"}, self.today,
                                   "www.skeppetgbg.se")
        self.assertEqual(rows[0]["bands"], ["example"])
        self.assertEqual(rows[0]["city"], "Gothenburg")

    def test_preshow_matches_festival_from_next_day_source(self):
        main = dict(self.show, date="2027-01-09", src=[{"url": "https://example.org/rock--roll-festival/"}])
        other = dict(main, city="London")
        gigs.group_preshow([self.show, main, other], self.show, "**Local: A Rock & Roll Pre-Show**")
        self.assertEqual(self.show["festival"], "Rock & Roll")
        self.assertEqual(main["festival"], "Rock & Roll")
        self.assertNotIn("festival", other)

    def test_unavailable_flyer_preserves_listing(self):
        row = dict(self.show)
        del row["flyer"]
        with patch.object(gigs, "fetch", return_value=b"not an image"), self.assertLogs("gigs", level="WARNING"):
            gigs.regional_flyer(row, "https://giggly.uk/example.jpg")
        self.assertNotIn("flyer", row)
        self.assertEqual(row["bands"], ["example"])

    def test_tokyo_guide_follows_pages_and_merges_ticket_links(self):
        def listing(name, day):
            return (f'<li class="jem-event"><meta itemprop="startDate" content="{day}">'
                    f'<h4><a href="/en/gigs/event/123">{name}</a></h4></li>')
        first = listing("Silk", "2027-01-08") + '<a href="/en/gigs?start=50">2</a>'
        second = listing("Example Band, Support Act", "2027-01-08")
        detail = """<h1 class="componentheading">Example Band, Support Act</h1>
            <meta itemprop="startDate" content="2027-01-08">
            <div itemprop="location"><meta itemprop="name" content="Warp"></div>
            <dd itemprop="addressLocality">Kichijoji</dd>
            <a href="https://livepocket.jp/e/example">Tickets</a>
            <a href="https://tiget.net/events/10">TIGET</a>"""
        rows = [dict(self.show, city="Musashino", country="Japan", venue="WARP", src=[])]
        with patch.object(gigs, "fetch", side_effect=[first, second, detail] * 2):
            for _ in range(2):
                gigs.tokyo_guide(rows, self.names, {"example", "support"}, self.today)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["bands"], ["example", "support"])
        self.assertEqual([x["label"] for x in rows[0]["src"]], ["Tokyo Gig Guide", "LivePocket", "TIGET"])

    def test_tokyo_guide_ignores_past_show_even_with_live_ticket_link(self):
        page = gigs.BeautifulSoup("""<h1 class="componentheading">Example Band</h1>
            <meta itemprop="startDate" content="2027-01-07">
            <div itemprop="location"><meta itemprop="name" content="Garret"></div>
            <iframe src="https://maps.google.com/maps?q=loc:35.661411,+139.698380"></iframe>
            <a href="https://livepocket.jp/e/example">Tickets</a>""", "html.parser")
        rows = []
        args = (rows, page, self.names, {"example"})
        url = "https://tokyogigguide.com/en/gigs/event/123"
        gigs.guide_event(*args, self.today, url)
        self.assertFalse(rows)
        gigs.guide_event(*args, self.today - timedelta(days=1), url)
        self.assertEqual(rows[0]["city"], "Tokyo")
        self.assertEqual(rows[0]["lon"], 139.69838)

    def test_extra_chill_sitemaps_paging_and_window(self):
        maps = [b"<loc>https://events.extrachill.com/wp-sitemap-taxonomies-artist-1.xml</loc>"
                b"<loc>https://events.extrachill.com/wp-sitemap-upcoming-1.xml</loc>",
                b"<loc>https://events.extrachill.com/artist/example-band</loc>",
                b"<loc>https://events.extrachill.com/events/other-with-support-act-at-club</loc>"]
        with patch.object(gigs, "fetch", side_effect=maps):
            self.assertEqual(gigs.extra_targets({"example": "example band", "support": "support act"}, self.names),
                             ["example band", "support act"])
        event = dict(id=1, status="EventScheduled", datetime="2027-01-08T23:00:00")
        rows = [event, dict(event, id=2, status="EventCancelled"), dict(event, id=3, datetime="2027-01-07")]
        payload = dict(dates=[dict(date="2027-01-08", events=rows)], total=21, has_more=True)
        with patch.object(gigs, "fetch", side_effect=[json.dumps(payload), json.dumps(dict(payload, has_more=False))]) as fetch:
            self.assertEqual(list(gigs.extra_listings(["example band"], self.today)), [("2027-01-08", event)])
            self.assertIn("page=2", fetch.call_args.args[0])

    def test_extra_chill_credits_and_namesakes(self):
        event = dict(title="Example Band", venue=dict(city="Paris", country="FR", name="Alhambra",
                     latitude=48.8, longitude=2.4), permalink=gigs.EXTRA + "/events/example",
                     source=dict(name="Promoter", url="https://promoter.example/show"),
                     taxonomies=dict(artist=[dict(name="Example Band")]))
        active = {"example": "example band", "silk": "silk"}
        homes = {"example": ("FR", "Paris", "France"), "silk": ("US", "Austin", "United States")}
        shows = []
        def check(e):
            with patch.object(gigs, "extra_targets", return_value=[]), patch.object(
                    gigs, "extra_listings", return_value=[("2027-01-08", e)]):
                gigs.extra_chill(shows, active, self.names, homes, self.today)
        check(dict(event, title="Festival Day 2"))
        check(dict(event, taxonomies=dict(artist=[dict(name="Silk")])))
        self.names["example band"].add("other")
        check(event)
        self.assertFalse(shows)
        self.names["example band"].remove("other")
        check(event)
        check(event)
        self.assertEqual(len(shows), 1)
        self.assertEqual([s["label"] for s in shows[0]["src"]], ["Extra Chill", "Promoter"])
        shows[:] = [deepcopy(self.show)]
        check(event)
        self.assertEqual(len(shows), 1)
        self.assertEqual(shows[0]["flyer"], "original.jpg")
        self.assertEqual(len(shows[0]["src"]), 3)

    def test_extra_chill_tour_requires_shared_bill(self):
        event = dict(title="Example Band", venue=dict(city="Paris", country="FR", name="Alhambra",
                     latitude=48.8, longitude=2.4), permalink=gigs.EXTRA + "/events/example",
                     taxonomies=dict(artist=[dict(name=name) for name in ("Example Band", "Opener", "Headliner")]))
        new = dict(event, venue=dict(event["venue"], city="Lyon"), permalink=gigs.EXTRA + "/events/tour")
        different = dict(new, taxonomies=dict(artist=[dict(name="Example Band")]))
        rows = [("2027-01-10", different), ("2027-01-09", new), ("2027-01-08", event)]
        shows = [deepcopy(self.show)]
        with patch.object(gigs, "extra_targets", return_value=[]), patch.object(gigs, "extra_listings", return_value=rows):
            gigs.extra_chill(shows, {"example": "example band"}, self.names,
                             {"example": ("US", "Queens", "United States"), "support": ("FR", "Lyon", "France")}, self.today)
        self.assertEqual([s["date"] for s in shows], ["2027-01-08", "2027-01-09"])

    def test_prune_past_shows_and_unknown_bands(self):
        old = dict(deepcopy(self.show), date="2027-01-07")
        fest = dict(deepcopy(self.show), date="2026-12-25", end_date="2027-01-08")
        gone = dict(deepcopy(self.show), bands=["deleted"])
        mixed = dict(deepcopy(self.show), bands=["example", "deleted"])
        shows = [old, fest, gone, mixed]
        gigs.prune(shows, self.today, {"example"})
        self.assertEqual(shows, [fest, mixed])
        self.assertEqual(mixed["bands"], ["example"])

    def test_verify_sources(self):
        curated = {"k": "other", "label": "Reddit", "url": "https://www.reddit.com/r/Screamo/comments/x"}
        cancelled = deepcopy(self.show)
        delisted = deepcopy(self.show)
        delisted["src"][0]["url"] = gigs.SONGKICK + "/concerts/2"
        kept = deepcopy(self.show)
        kept["src"] = [{"k": "songkick", "url": gigs.SONGKICK + "/concerts/3"}, curated]
        listed = deepcopy(self.show)
        listed["src"][0]["url"] = gigs.SONGKICK + "/concerts/4"
        past = dict(deepcopy(self.show), date="2027-01-07")
        states = {self.show["src"][0]["url"]: "cancelled", gigs.SONGKICK + "/concerts/2": "gone",
                  gigs.SONGKICK + "/concerts/3": "gone"}
        checked = []

        def check(url):
            checked.append(url)
            return states.get(url, "ok")
        shows = [cancelled, delisted, kept, listed, past]
        gigs.listed.clear()
        gigs.listed.add(gigs.SONGKICK + "/concerts/4")
        try:
            gigs.verify_sources(shows, self.today, check)
        finally:
            gigs.listed.clear()
        self.assertEqual(shows, [kept, listed, past])
        self.assertEqual(kept["src"], [curated])
        self.assertNotIn(curated["url"], checked)
        self.assertNotIn(gigs.SONGKICK + "/concerts/4", checked)

    def test_listing_state(self):
        class Response:
            def __init__(self, url, body):
                self.url, self.body = url, body
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return self.body
        url = gigs.SONGKICK + "/concerts/1-a"
        page = '<script type="application/ld+json">{"@type": "MusicEvent", "eventStatus": "%s"}</script>'
        cases = [(Response(url, (page % "https://schema.org/EventCancelled").encode()), "cancelled"),
                 (Response(url, (page % "https://schema.org/EventScheduled").encode()), "ok"),
                 (Response(gigs.SONGKICK + "/artists/1-a", b"<html></html>"), "gone"),
                 (Response(url, b"<html></html>"), "ok"),
                 (gigs.HTTPError(url, 404, "", {}, None), "gone"),
                 (gigs.HTTPError(url, 500, "", {}, None), None)]
        for result, expected in cases:
            def opener(*args, **kwargs):
                if isinstance(result, Exception):
                    raise result
                return result
            with patch.object(gigs, "urlopen", opener), patch.object(gigs, "sleep"), \
                    patch.object(gigs, "CACHE", gigs.Path("/nonexistent-gig-cache")):
                self.assertEqual(gigs.listing_state(url), expected)
