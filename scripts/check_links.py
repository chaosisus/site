"""Audit catalogue photos and YouTube streams, and prepare review artifacts."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import os
import re
import socket
import ssl
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import yaml
from bs4 import BeautifulSoup
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
Loader = getattr(yaml, 'CSafeLoader', yaml.SafeLoader)
Dumper = getattr(yaml, 'CSafeDumper', yaml.SafeDumper)
BC_HOST = re.compile(r'(?:[a-z0-9-]+\.)?bandcamp\.com')
BC_IMAGE = re.compile(r'https://f\d+\.bcbits\.com/img/\d+_\d+\.(?:jpg|png)')
VIDEO = re.compile(r'[\w-]{11}', re.ASCII)
PLAYLIST = re.compile(r'[\w-]{12,100}', re.ASCII)
SITE = 'https://chaosis.us/'
NOT_FOUND = {404, 410}
DEAD_LIVE_LINKS = {'HTTP 404', 'HTTP 410', 'YouTube video removed or private'}
BROWSER_AGENT = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/140.0.0.0 Safari/537.36'


@dataclass(frozen=True)
class Result:
    state: str
    detail: str = ''
    context: str = ''


OK = Result('ok')


def dead(detail):
    return Result('dead', detail)


def unknown(detail, context=''):
    return Result('unknown', detail, context)


def status_result(status):
    return dead(f'HTTP {status}') if status in NOT_FOUND else unknown(f'HTTP {status}' if status else 'request failed')


def parts(url):
    return urlsplit(url or '')


def web_url(url):
    p = parts(url)
    return p.scheme in ('http', 'https') and bool(p.hostname) and p.username is None


class MetadataRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not web_url(newurl):
            return None
        if not getattr(req, 'photo_request', False) and parts(req.full_url).hostname != parts(newurl).hostname:
            return None
        redirect = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirect:
            redirect.photo_request = getattr(req, 'photo_request', False)
        return redirect


def request_error(error):
    reason = error.reason if isinstance(error, URLError) else error
    if isinstance(reason, TimeoutError):
        return 'Connection timed out'
    if isinstance(reason, socket.gaierror):
        return 'DNS lookup failed'
    if isinstance(reason, ssl.SSLError):
        return 'TLS connection failed'
    return type(reason).__name__ if isinstance(reason, Exception) else 'Connection failed'


def fetch(url, *, photo=False, limit=2_000_000, key=None):
    if not web_url(url):
        return 0, '', b''
    headers = {'User-Agent': BROWSER_AGENT, 'Referer': SITE}
    if key:
        headers['X-Goog-Api-Key'] = key
    request = Request(url, headers=headers)
    request.photo_request = photo
    try:
        with build_opener(MetadataRedirect).open(request, timeout=12) as response:
            mime = response.headers.get_content_type()
            if not photo and mime not in ('application/json', 'text/html'):
                return response.status, mime, b''
            return response.status, mime, response.read(limit)
    except HTTPError as error:
        return error.code, '', b''
    except (URLError, OSError, ValueError, HTTPException) as error:
        return 0, request_error(error), b''


def parsed_json(body):
    try:
        value = json.loads(body)
    except (ValueError, UnicodeError):
        return {}
    return value if isinstance(value, dict) else {}


def image_check(status, mime, body):
    if not status:
        return unknown('request failed', mime)
    if status != 200:
        return status_result(status)
    if mime == 'image/svg+xml':
        return OK if re.search(rb'<svg(?:\s|>)', body) else unknown('invalid SVG response')
    try:
        with Image.open(io.BytesIO(body)) as image:
            return OK if min(image.size) > 0 else unknown('invalid image dimensions')
    except (OSError, ValueError, Image.DecompressionBombError):
        if mime.startswith('image/') and body:
            return unknown('unrecognized image response', f'Response type: {mime}')
        return unknown('response could not be verified as an image', f'Response type: {mime or "unknown"}')


class Requests:
    def __init__(self):
        self.slots = asyncio.Semaphore(24)
        self.next_request = defaultdict(float)
        self.rate_limited_until = defaultdict(float)
        self.locks = defaultdict(asyncio.Lock)

    async def pace(self, host, delay):
        async with self.locks[host]:
            loop = asyncio.get_running_loop()
            while self.next_request[host] > loop.time():
                await asyncio.sleep(self.next_request[host] - loop.time())
            self.next_request[host] = loop.time() + delay

    async def get(self, url, **kwargs):
        host = parts(url).hostname
        loop = asyncio.get_running_loop()
        async with self.slots:
            await self.pace(host, 0.15)
            if loop.time() < self.rate_limited_until[host]:
                return 429, '', b''
            response = await asyncio.to_thread(fetch, url, **kwargs)
            if response[0] == 429:
                self.rate_limited_until[host] = loop.time() + 60
            return response


def html_json(soup, attr):
    element = soup.find(attrs={attr: True})
    return parsed_json(element[attr]) if element else {}


def camp_status(status, html):
    if status != 200:
        return status_result(status)
    if any(marker in html for marker in ('_fs-ch-', 'Client Challenge', 'cf-chl-')):
        return unknown('Bandcamp challenge')
    return OK


def camp_album(html, album, track):
    soup = BeautifulSoup(html, 'html.parser')
    data = html_json(soup, 'data-tralbum')
    if not data:
        return unknown('Bandcamp release metadata missing')
    current = data.get('current') or {}
    if album and str(data.get('id') or current.get('id')) != album:
        return dead('Bandcamp link points to a different album than the embed')
    tracks = data.get('trackinfo') or []
    if track and not album:
        tracks = [entry for entry in tracks if str(entry.get('track_id') or entry.get('id')) == track]
    if not tracks:
        return unknown('Bandcamp release track list missing')
    if any('file' not in entry for entry in tracks):
        return unknown('Bandcamp release stream metadata missing')
    return OK if all(entry['file'] for entry in tracks) else dead('Bandcamp release has tracks without public audio')


def camp_embed(html, track, full_album):
    soup = BeautifulSoup(html, 'html.parser')
    data = html_json(soup, 'data-player-data')
    if data.get('killed') in (True, 1) or data.get('band_enabled') in (False, 0):
        return dead('Bandcamp disabled the embedded player')
    if data.get('subscriber_only') is True:
        return dead('Bandcamp embedded playback requires a subscription')
    domains = data.get('exclusive_permitted_domains')
    if (data.get('exclusive_show_anywhere') in (False, 0) and isinstance(domains, list) and domains
            and all(isinstance(domain, str) for domain in domains)
            and parts(SITE).hostname not in {domain.lower() for domain in domains}):
        return dead('Bandcamp disables embedding on the site domain')
    tracks = data.get('tracks') or []
    if not tracks:
        return unknown('Bandcamp embed track metadata missing')
    if track and not any(str(entry.get('id') or entry.get('track_id')) == track for entry in tracks):
        return dead('Bandcamp embed does not list the configured track')
    if track and not full_album:
        tracks = [entry for entry in tracks if str(entry.get('id') or entry.get('track_id')) == track]
    if any('file' not in entry for entry in tracks):
        return unknown('Bandcamp embed stream metadata missing')
    return OK if all(entry['file'] for entry in tracks) else dead('Bandcamp embed withholds audio for one or more tracks')


class Bandcamp:
    def __init__(self, http, pages=None):
        self.http = http
        self.pages = pages
        self.challenge_failures = 0

    @staticmethod
    async def route(route):
        # Allow Bandcamp documents and the scripts needed to display them.
        # Player media and requests to media CDNs never enter the probe.
        url = parts(route.request.url)
        resource = route.request.resource_type
        bandcamp = BC_HOST.fullmatch(url.hostname or '')
        page = re.fullmatch(r'/(?:music/?|(?:album|track)/[^/]+/?|EmbeddedPlayer/.*)?', url.path)
        challenge = url.path.startswith(('/_fs-ch-', '/fastly/'))
        if bandcamp and ((resource == 'document' and page) or challenge and resource != 'media'):
            await route.continue_()
        else:
            await route.abort()

    @classmethod
    @asynccontextmanager
    async def session(cls, http, enabled):
        if not enabled:
            yield cls(http)
            return
        from playwright.async_api import async_playwright

        async with async_playwright() as pw:
            async with await pw.chromium.launch(channel='chromium') as browser:
                context = await browser.new_context(user_agent=BROWSER_AGENT, service_workers='block')
                await context.route('**/*', cls.route)
                pages = asyncio.Queue()
                for _ in range(8):
                    pages.put_nowait(await context.new_page())
                yield cls(http, pages)

    async def page(self, url):
        if not self.pages:
            status, _, body = await self.http.get(url)
            return status, body.decode('utf-8', errors='replace'), url
        if self.challenge_failures >= 24:
            return 0, '', url
        from playwright.async_api import Error as BrowserError

        page = await self.pages.get()
        try:
            await self.http.pace('bandcamp-browser', 0.25)
            if self.challenge_failures >= 24:
                return 0, '', url
            response = await page.goto(url, referer=SITE, wait_until='domcontentloaded', timeout=16000)
            status = response.status if response else 0
            html = await page.content() if status == 200 else ''
            if camp_status(status, html).detail == 'Bandcamp challenge':
                try:
                    await page.wait_for_function(
                        "() => !/_fs-ch-|Client Challenge|cf-chl-/.test(document.documentElement.innerHTML)",
                        timeout=7000,
                    )
                    html = await page.content()
                    self.challenge_failures = 0
                except BrowserError:
                    self.challenge_failures += 1
            if status in (403, 429, 503):
                self.challenge_failures += 1
                if status == 429:
                    loop = asyncio.get_running_loop()
                    self.http.next_request['bandcamp-browser'] = loop.time() + 60
            return status, html, page.url
        except BrowserError:
            return 0, '', url
        finally:
            self.pages.put_nowait(page)

    async def check(self, url, album, track):
        status, html, _ = await self.page(url)
        result = camp_status(status, html)
        if result == OK:
            result = camp_album(html, album, track)
        if result.state == 'dead' or not (album or track):
            return result
        status, html, _ = await self.page(camp_embed_url(album, track))
        player = camp_status(status, html)
        if player == OK:
            player = camp_embed(html, track, bool(album))
        return result if player == OK else player


def camp_embed_url(album, track):
    target = f'album={album}' if album else f'track={track}'
    select = f'track={track}/' if album and track else ''
    return f'https://bandcamp.com/EmbeddedPlayer/{target}/size=large/artwork=none/tracklist=true/{select}'


def youtube_url(url):
    p = parts(url)
    query = parse_qs(p.query)
    if p.hostname == 'youtu.be':
        return p.path.strip('/'), ''
    if p.hostname in ('www.youtube.com', 'youtube.com', 'm.youtube.com', 'www.youtube-nocookie.com'):
        video = query.get('v', [''])[0]
        if p.path.startswith(('/shorts/', '/embed/', '/live/')):
            video = p.path.split('/')[2]
        return video, query.get('list', [''])[0]
    return '', ''


def video_ids(listen):
    embed = listen.get('embed') or {}
    video, playlist = youtube_url(listen['url'])
    ids = list(embed.get('videos') or [])
    page = parts(listen['url'])
    if page.hostname in ('www.youtube.com', 'youtube.com', 'm.youtube.com') and page.path == '/watch_videos':
        for value in parse_qs(page.query).get('video_ids', []):
            ids.extend(value.split(','))
    if embed.get('video'):
        ids.append(embed['video'])
    if VIDEO.fullmatch(video):
        ids.append(video)
    playlists = list(dict.fromkeys(i for i in [embed.get('playlist'), playlist if not video else ''] if i))
    return list(dict.fromkeys(ids)), playlists


def yt_video_result(entry):
    status = entry.get('status') or {}
    details = entry.get('contentDetails') or {}
    if status.get('privacyStatus') == 'private':
        return dead('YouTube video removed or private')
    if (status.get('embeddable') is False
            or details.get('contentRating', {}).get('ytRating') == 'ytAgeRestricted'):
        return dead('Embedding unavailable')
    regions = details.get('regionRestriction') or {}
    if regions.get('allowed') == []:
        return dead('YouTube video is blocked in every country')
    if regions.get('allowed') or regions.get('blocked'):
        return unknown('YouTube video has regional restrictions')
    return OK if status.get('embeddable') is True else unknown('YouTube embed permission missing')


async def youtube_catalogue(http, listens, key):
    ids, lists = set(), set()
    for listen in listens:
        videos, playlists = video_ids(listen)
        ids.update(v for v in videos if VIDEO.fullmatch(v))
        lists.update(p for p in playlists if PLAYLIST.fullmatch(p))
    video_results, playlist_results = {}, {}
    if not key:
        return video_results, playlist_results

    async def api(method, **params):
        url = 'https://youtube.googleapis.com/youtube/v3/' + method + '?' + urlencode(params)
        status, _, body = await http.get(url, key=key)
        if status in NOT_FOUND:
            status, _, body = await http.get(url, key=key)
        return status, parsed_json(body)

    async def playlist_members(playlist):
        members, next_page = set(), ''
        while True:
            status, data = await api('playlistItems', part='contentDetails', playlistId=playlist,
                                     maxResults=50, pageToken=next_page)
            if status in NOT_FOUND:
                return dead('YouTube playlist unavailable'), set()
            if status == 429:
                return unknown('HTTP 429'), set()
            if status != 200 or not isinstance(data.get('items'), list):
                return unknown('YouTube playlist API unavailable'), set()
            members.update(item.get('contentDetails', {}).get('videoId') for item in data['items'])
            next_page = data.get('nextPageToken')
            if not next_page:
                if None in members:
                    return unknown('YouTube playlist has entries without video IDs'), set()
                return (OK if members else dead('YouTube playlist has no public entries')), members

    for playlist, result in zip(sorted(lists), await asyncio.gather(*(playlist_members(p) for p in sorted(lists)))):
        playlist_results[playlist] = result
        ids.update(result[1])

    async def videos(batch):
        params = dict(part='status,contentDetails', id=','.join(batch))
        status, data = await api('videos', **params)
        if status == 429:
            return dict.fromkeys(batch, unknown('HTTP 429'))
        if status != 200 or not isinstance(data.get('items'), list):
            return dict.fromkeys(batch, unknown('YouTube video API unavailable'))
        entries = {item['id']: item for item in data['items']}
        if set(batch) - entries.keys():
            status, second = await api('videos', **params)
            if status == 429:
                return dict.fromkeys(batch, unknown('HTTP 429'))
            if status != 200 or not isinstance(second.get('items'), list):
                return dict.fromkeys(batch, unknown('YouTube video API retry unavailable'))
            entries.update((item['id'], item) for item in second['items'])
        return {v: yt_video_result(entries[v]) if v in entries else dead('YouTube video removed or private')
                for v in batch}

    ordered = sorted(ids)
    for result in await asyncio.gather(*(videos(ordered[i:i + 50]) for i in range(0, len(ordered), 50))):
        video_results.update(result)
    return video_results, playlist_results


def archive_result(status, data, files):
    if status != 200:
        return status_result(status)
    if not data:
        return dead('Internet Archive item missing')
    if data.get('is_dark') is True or (data.get('metadata') or {}).get('access-restricted-item') == 'true':
        return dead('Internet Archive item is restricted')
    entries = {file.get('name'): file for file in data.get('files') or []}
    missing = [file for file in files if file not in entries or entries[file].get('private') in (True, 'true')]
    if missing:
        return dead(f'{len(missing)} configured Internet Archive file(s) missing or private')
    return OK if files else unknown('no Internet Archive files configured')


def platform(listen):
    embed = listen.get('embed') or {}
    return embed.get('type') or listen.get('platform') or 'youtube'


def camp_profile(url):
    p = parts(url)
    return (p.scheme == 'https' and p.hostname and p.hostname.endswith('.bandcamp.com')
            and p.path in ('', '/', '/music', '/music/'))


def profile_links(band):
    return list(dict.fromkeys(link['url'] for link in band.get('links') or []
                              if camp_profile(link.get('url'))))


def name_key(text):
    return re.sub(r'[\W_]+', '', (text or '').casefold())


async def photo_dimensions(http, url):
    status, mime, body = await http.get(url, photo=True, limit=8_000_000)
    if status != 200 or not mime.startswith('image/'):
        return None
    try:
        with Image.open(io.BytesIO(body)) as decoded:
            width, height = decoded.size
            decoded.verify()
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    return (width, height) if min(width, height) >= 150 else None


async def replacement_photo(bandcamp, http, band, current):
    # Last.fm can still serve the same upload with a different extension
    # or hostname. Keep its existing credit and provenance in that case.
    original = current['url']
    match = re.fullmatch(r'https://lastfm(?:-img)?\.freetls\.fastly\.net/i/u/ar0/([0-9a-f]{32})\.jpg', original)
    if match:
        base = f'https://lastfm-img.freetls.fastly.net/i/u/ar0/{match[1]}'
        alternate = f'https://lastfm.freetls.fastly.net/i/u/ar0/{match[1]}.jpg'
        for candidate in (f'{base}.png', alternate):
            size = await photo_dimensions(http, candidate) if candidate != original else None
            if size:
                return dict(current, url=candidate, width=size[0], height=size[1])

    for url in profile_links(band):
        status, html, final_url = await bandcamp.page(url)
        if camp_status(status, html) != OK or parts(url).hostname != parts(final_url).hostname:
            continue
        soup = BeautifulSoup(html, 'html.parser')
        name = soup.select_one('#band-name-location .title')
        image = soup.select_one('.bio-pic a.popupImage[href]')
        names = {name_key(value) for value in [band['name'], *(band.get('aka') or [])]}
        if not name or name_key(name.get_text(strip=True)) not in names or not image:
            continue
        candidate = image['href']
        if not BC_IMAGE.fullmatch(candidate) or candidate == current['url']:
            continue
        size = await photo_dimensions(http, candidate)
        if size:
            return dict(url=candidate, width=size[0], height=size[1], page=url,
                        credit=f'{band["name"]} on Bandcamp')
    return None


def release_key(record):
    source = record.get('source')
    if not source or not record.get('year') or not record.get('title'):
        return None
    if record.get('type') == 'split' and not record.get('with'):
        return None
    return (source, record['title'], record['year'], record.get('type'))


def same_split(band, record, other_band, other_record):
    participants = {name_key(name) for name in [band['name'], *(record.get('with') or [])]}
    other_participants = {name_key(name) for name in [other_band['name'], *(other_record.get('with') or [])]}
    return participants == other_participants


def same_tracklist(left, right):
    a = [name_key(track.get('title')) for track in left.get('tracks') or []]
    b = [name_key(track.get('title')) for track in right.get('tracks') or []]
    return bool(a) and all(a) and a == b


def check_cache_key(listen):
    return json.dumps([listen['url'], listen.get('embed'), platform(listen)], sort_keys=True)


class Audit:
    def __init__(self, http, bandcamp, video_results, playlists):
        self.http = http
        self.bandcamp = bandcamp
        self.videos = video_results
        self.playlists = playlists
        self.probes = {}
        self.photos = {}
        self.oembeds = {}

    async def photo(self, url):
        if url not in self.photos:
            async def check():
                if url.startswith('/images/'):
                    images = ROOT / 'static/images'
                    path = (images.parent / url.lstrip('/')).resolve()
                    if not path.is_relative_to(images):
                        return unknown('invalid local image path')
                    try:
                        with path.open('rb') as image:
                            return image_check(200, '', image.read(524288))
                    except FileNotFoundError:
                        return dead('local image missing')
                    except OSError as error:
                        return unknown('request failed', request_error(error))
                status, mime, body = await self.http.get(url, photo=True, limit=65536)
                result = image_check(status, mime, body)
                if result.state == 'unknown' and status == 200 and len(body) == 65536:
                    return image_check(*(await self.http.get(url, photo=True, limit=524288)))
                return result
            self.photos[url] = asyncio.create_task(self.confirm(check, retry_unknown={
                'request failed', 'response could not be verified as an image',
                'unrecognized image response', 'invalid SVG response',
            }))
        return await self.photos[url]

    @staticmethod
    async def confirm(check, retry_unknown=()):
        result = await check()
        if result.state == 'dead' or result.detail in retry_unknown:
            await asyncio.sleep(2)
            result = await check()
        return result

    async def oembed(self, video):
        if video not in self.oembeds:
            async def check():
                url = 'https://www.youtube.com/oembed?' + urlencode(
                    dict(format='json', url='https://www.youtube.com/watch?v=' + video))
                status, _, body = await self.http.get(url)
                if status == 200 and parsed_json(body).get('type') == 'video':
                    return OK
                return status_result(status) if status != 200 else unknown('invalid YouTube oEmbed response')
            self.oembeds[video] = asyncio.create_task(self.confirm(check))
        return await self.oembeds[video]

    async def youtube(self, listen):
        ids, playlists = video_ids(listen)
        results = []
        for playlist in playlists:
            result, members = self.playlists.get(playlist, (unknown('playlist check requires YouTube Data API'), set()))
            results.append(result)
            ids.extend(sorted(members - set(ids)))
        if not ids and not results:
            return unknown('unrecognized YouTube link')
        for video in ids:
            if not VIDEO.fullmatch(video):
                results.append(unknown('invalid YouTube video ID'))
            elif video in self.videos:
                results.append(self.videos[video])
            else:
                results.append(await self.oembed(video))
        # A known failure still counts if another playlist video was throttled.
        return next((result for state in ('dead', 'unknown') for result in results
                     if result.state == state and result.detail != 'HTTP 429'),
                    unknown('HTTP 429') if unknown('HTTP 429') in results else OK)

    async def stream(self, listen):
        key = check_cache_key(listen)
        if key not in self.probes:
            self.probes[key] = asyncio.create_task(self.check_stream(listen))
        return await self.probes[key]

    async def check_stream(self, listen):
        embed = listen.get('embed') or {}
        kind = platform(listen)
        url = listen['url']
        if kind == 'youtube':
            return await self.youtube(listen)
        if kind == 'bandcamp' and BC_HOST.fullmatch(parts(url).hostname or '') and re.fullmatch(r'/(album|track)/[^/]+/?', parts(url).path):
            album = str(embed.get('album') or '')
            track = str(embed.get('track') or '')
            if any(value and not re.fullmatch(r'[0-9]+', value) for value in (album, track)):
                return unknown('invalid Bandcamp embed ID')
            return await self.confirm(lambda: self.bandcamp.check(url, album, track))
        if kind == 'archive' and re.fullmatch(r'[\w.-]+', str(embed.get('item') or ''), re.ASCII):
            async def check():
                status, mime, body = await self.http.get('https://archive.org/metadata/' + quote(embed['item'], safe=''))
                if status == 200 and (mime != 'application/json' or not body.startswith(b'{')):
                    return unknown('Internet Archive metadata response could not be verified')
                data = parsed_json(body)
                if status == 200 and not data and body.strip() != b'{}':
                    return unknown('Internet Archive metadata response could not be verified')
                return archive_result(status, data, embed.get('files') or [])
            return await self.confirm(check)
        return unknown('unsupported stream URL or embed')


def listen_of(section, row):
    if section == 'releases':
        return row.get('listen') or {}
    return {'url': row.get('url'), 'embed': row.get('embed')}


def target_id(slug, section, row, url):
    identity = [slug, section, row.get('title'), row.get('year'), row.get('source'), row.get('with'), url]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:20]


async def release_replacement(audit, band, record, listen, index):
    if platform(listen) == 'bandcamp':
        embed = listen.get('embed') or {}
        album, track = (str(embed.get(field) or '') for field in ('album', 'track'))
        if (album or track) and all(not value or re.fullmatch(r'[0-9]+', value) for value in (album, track)):
            status, html, _ = await audit.bandcamp.page(camp_embed_url(album, track))
            if camp_status(status, html) == OK and camp_embed(html, track, bool(album)) == OK:
                data = html_json(BeautifulSoup(html, 'html.parser'), 'data-player-data')
                url = data.get('linkback')
                if web_url(url) and url != listen['url'] and BC_HOST.fullmatch(parts(url).hostname or ''):
                    candidate = dict(listen, url=url)
                    if await audit.stream(candidate) == OK:
                        return candidate

    # A second listing of a split can cover a different side. Require matching
    # participant credits and track lists before copying an existing player.
    matches = {}
    key = release_key(record)
    if key:
        for other, release in index[key]:
            candidate = listen_of('releases', release)
            if (other is band or key[-1] == 'split') and same_split(band, record, other, release):
                if (candidate.get('url') and candidate.get('embed') and candidate != listen
                        and same_tracklist(listen, candidate) and await audit.stream(candidate) == OK):
                    matches[check_cache_key(candidate)] = candidate
    if len(matches) == 1:
        return next(iter(matches.values()))
    if matches:
        return None

    # A sourced Bandcamp release or a same-title item on the band's known
    # artist profile is a lead. Require the exact credits, year and track list.
    if record.get('type') in ('split', 'comp') or not record.get('year'):
        return None
    title_slug = re.sub(r'[^a-z0-9]+', '-', record['title'].casefold()).strip('-')
    sources = []
    source = record.get('source')
    if source and BC_HOST.fullmatch(parts(source).hostname or '') and re.fullmatch(r'/album/[^/]+/?', parts(source).path):
        sources.append(source)
    if title_slug:
        sources.extend(f'https://{parts(url).hostname}/album/{title_slug}' for url in profile_links(band))
    names = {name_key(n) for n in [band['name'], *(band.get('aka') or [])]}
    for url in dict.fromkeys(sources):
        if url == listen['url']:
            continue
        status, html, final = await audit.bandcamp.page(url)
        if camp_status(status, html) != OK or parts(url).hostname != parts(final).hostname:
            continue
        data = html_json(BeautifulSoup(html, 'html.parser'), 'data-tralbum')
        current = data.get('current') or {}
        tracks = data.get('trackinfo') or []
        album = data.get('id') or current.get('id')
        if (not album or data.get('item_type') != 'album' or data.get('album_is_preorder')
                or name_key(data.get('artist')) not in names or any(
                    track.get('artist') and name_key(track['artist']) not in names for track in tracks)
                or name_key(current.get('title')) != name_key(record['title'])):
            continue
        try:
            year = parsedate_to_datetime(current.get('release_date') or '').year
        except (ValueError, TypeError):
            continue
        if year != record['year'] or not same_tracklist(listen, {'tracks': tracks}):
            continue
        candidate = dict(url=final, platform='bandcamp', embed=dict(type='bandcamp', album=album))
        if await audit.stream(candidate) == OK:
            return candidate
    return None


def review_text(item, replacement):
    label = 'profile photo' if item['section'] == 'photo' else item['title']
    title = f'{"Replace" if replacement else "Review"} {label} for {item["slug"]}'
    url = item['url']
    body = (f'<!-- catalogue-link:{item["id"]} -->\n\n'
            f'Catalogue profile: {SITE}bands/{item["slug"]}/\n\n'
            f'Current URL: <{url}>\n\n'
            f'Check result: {item["detail"]}.\n')
    if replacement:
        body += f'\nProposed replacement: <{replacement["url"]}>\n'
        if item['section'] == 'photo':
            if replacement.get('page'):
                body += f'\nSource: <{replacement["page"]}>\n'
            body += (f'\n![Proposed profile photo]({replacement["url"]})\n\n'
                     'Please check the photo shows the right band and review the credit.\n')
        else:
            body += '\nPlease check the recording, track coverage and playback in the site player.\n'
    else:
        body += '\nThe checker found no replacement it could match to this entry. Please review.\n'
    return title.replace('\n', ' ')[:140], body


def stage_review(out, ident, original, title, body):
    bucket = out / ident
    bucket.mkdir(exist_ok=True)
    (bucket / 'title.txt').write_text(title + '\n')
    (bucket / 'body.md').write_text(body)
    (bucket / 'before.sha256').write_text(hashlib.sha256(original).hexdigest() + '\n')
    return bucket


def write_proposed_band(bucket, path, band):
    text = yaml.dump(band, Dumper=Dumper, sort_keys=False, allow_unicode=True, width=100000)
    if yaml.load(text, Loader=Loader) != band:
        raise ValueError(f'Could not preserve catalogue data for {path.name}')
    (bucket / path.name).write_text(text)


def stage(out, path, original, item, replacement):
    title, body = review_text(item, replacement)
    bucket = stage_review(out, item['id'], original, title, body)
    if replacement:
        band = yaml.load(original, Loader=Loader)
        if item['section'] == 'photo':
            band['photo'] = replacement
        else:
            band['releases'][item['index']]['listen'] = replacement
        write_proposed_band(bucket, path, band)


def stage_live_removals(out, path, original, items):
    slug = items[0]['slug']
    ids = {item['id'] for item in items}
    ident = hashlib.sha256(('live-removal:' + ','.join(sorted(ids))).encode()).hexdigest()[:20]
    band = yaml.load(original, Loader=Loader)
    band['live'] = [row for row in band['live'] if target_id(slug, 'live', row, row.get('url')) not in ids]
    lines = [f'<!-- catalogue-link:{item["id"]} -->\n'
             f'- {item["title"]} · <{item["url"]}> · {item["detail"]}'
             for item in items]
    title = f'Remove unavailable live videos for {slug}'
    body = f'Catalogue profile: {SITE}bands/{slug}/\n\n' + '\n'.join(lines) + '\n'
    bucket = stage_review(out, ident, original, title, body)
    write_proposed_band(bucket, path, band)
    return dict(id=ident, slug=slug, links=sorted(ids))


async def scan(args, http, bandcamp):
    if args.band and not re.fullmatch(r'[a-z0-9-]+', args.band):
        raise ValueError('invalid band slug')
    paths = sorted(args.catalogue.glob(f'{args.band or "*"}.yaml'))
    if not paths:
        raise ValueError('no band records found')
    entries, index, targets = {}, defaultdict(list), []
    for path in paths:
        if not re.fullmatch(r'[a-z0-9-]+', path.stem):
            raise ValueError(f'Unexpected filename {path.name}')
        original = path.read_bytes()
        band = yaml.load(original, Loader=Loader)
        entries[path.stem] = path, original, band
        photo = band.get('photo') or {}
        if photo.get('url'):
            targets.append((path.stem, 'photo', 0, {}, photo))
        for section in ('releases', 'live'):
            for offset, row in enumerate(band.get(section) or []):
                if section == 'releases' and release_key(row):
                    index[release_key(row)].append((band, row))
                listen = listen_of(section, row)
                if listen.get('url') and platform(listen) == 'youtube':
                    targets.append((path.stem, section, offset, row, listen))

    youtube = [listen for _, section, _, _, listen in targets if section != 'photo']
    videos, playlists = await youtube_catalogue(http, youtube, os.getenv('YOUTUBE_API_KEY'))
    audit = Audit(http, bandcamp, videos, playlists)
    args.out.mkdir(parents=True, exist_ok=True)
    jobs = [audit.photo(listen['url']) if section == 'photo' else audit.stream(listen)
            for _, section, _, _, listen in targets]
    observations = await asyncio.gather(*jobs)
    counts, unverified, findings, unknown_links, throttled = Counter(), Counter(), [], [], []
    history = getattr(args, 'previous_photos', None)
    previous = set(json.loads(history.read_text())) if history and history.exists() else set()
    failed_photos = set()
    live_removals = defaultdict(list)
    seen = set()
    for (slug, section, offset, row, listen), result in zip(targets, observations):
        category = 'photo' if section == 'photo' else platform(listen)
        ident = target_id(slug, section, row, listen['url'])
        item = dict(id=ident, slug=slug, section=section, index=offset, title=row.get('title') or section,
                    url=listen['url'], detail=result.detail)
        if result.context:
            item['context'] = result.context
        if result.detail == 'HTTP 429':
            throttled.append(item)
            continue
        counts[category, result.state] += 1
        if result.state == 'unknown':
            unverified[f'{category}: {result.detail}'] += 1
            unknown_links.append(item)
        if result.state != 'dead':
            continue
        if section == 'photo':
            failed_photos.add(ident)
            if history and ident not in previous:
                continue
        path, original, band = entries[slug]
        if ident in seen:
            continue
        seen.add(ident)
        if section == 'live':
            if result.detail in DEAD_LIVE_LINKS:
                live_removals[slug].append(item)
            findings.append(dict(item, replacement=False))
            continue
        replacement = None
        if section == 'photo':
            replacement = await replacement_photo(bandcamp, http, band, listen)
        elif section == 'releases':
            replacement = await release_replacement(audit, band, row, listen, index)
        stage(args.out, path, original, item, replacement)
        findings.append(dict(item, replacement=bool(replacement)))
    removals = [stage_live_removals(args.out, *entries[slug][:2], items)
                for slug, items in live_removals.items()]
    report = dict(coverage={category: {state: counts[category, state] for state in ('ok', 'dead', 'unknown')}
                            for category in sorted({category for category, _ in counts})},
                  unverified=dict(unverified.most_common()), unverified_links=unknown_links, findings=findings,
                  throttled=throttled, removals=removals, full_scan=not args.band,
                  catalogue={path.name: hashlib.sha256(original).hexdigest() for path, original, _ in entries.values()})
    (args.out / 'failed-photos.json').write_text(json.dumps(sorted(failed_photos)))
    if history:
        print(f'{len(failed_photos - previous)} photo failures awaiting another scheduled scan.\n')
    (args.out / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print('| Link | Passed | Failed this scan | Unverified |\n| --- | ---: | ---: | ---: |')
    for category, results in report['coverage'].items():
        print(f'| {category} | {results["ok"]} | {results["dead"]} | {results["unknown"]} |')
    replacements = sum(row['replacement'] for row in findings)
    issue_types = {('photo' if row['section'] == 'photo' else 'youtube', row['detail'])
                   for row in findings + unknown_links if row['section'] != 'live'}
    print(f'\n{replacements} replacement proposals, {len(removals)} live-video removal proposals, '
          f'{len(issue_types)} issue categories.')
    for reason, count in unverified.most_common(15):
        print(f'\n- {reason} ({count})')


async def run(args):
    http = Requests()
    async with Bandcamp.session(http, enabled=args.bandcamp_browser) as bandcamp:
        await scan(args, http, bandcamp)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalogue', type=Path, default=ROOT / 'data/bands')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--previous-photos', type=Path, help='require photo failures in the previous scan')
    parser.add_argument('--band', help='check only this band')
    parser.add_argument('--bandcamp-browser', action='store_true', help='load Bandcamp pages in Chromium')
    asyncio.run(run(parser.parse_args()))
