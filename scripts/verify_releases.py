"""Verify Discover candidates in the read-only job and stage single-band PRs."""
import io
import json
import re
import sys
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import yaml
from PIL import Image

if __package__:
    from . import release_history
    from .check_releases import Catalogue, ROOT, canonical, grouped, key, profiles
else:
    import release_history
    from check_releases import Catalogue, ROOT, canonical, grouped, key, profiles


ALBUM = re.compile(r'https://([a-z0-9-]+\.bandcamp\.com)/album/[a-z0-9_-]+')


def candidate(lead, band, today):
    if lead['bands'] != [band['slug']] or lead['date'] > today.isoformat():
        return None
    own = set(profiles(band))
    names = {key(name) for name in [band['name'], *(band.get('aka') or [])]}
    matches = []
    for edition in lead['editions']:
        url = ALBUM.fullmatch(edition['url'])
        if (url and url[1] in own and key(edition['artist']) in names
                and edition['preorder'] is False):
            matches.append(edition)
    if len(matches) != 1:
        return None
    edition = matches[0]
    for old in band.get('releases') or []:
        if key(old['title']) == key(edition['title']):
            if old.get('listen') or old.get('source') != edition['url']:
                return None
    return edition


def split_partners(album, band):
    own = {key(n) for n in [band['name'], *(band.get('aka') or [])]}
    partners = {}
    current = album['current']
    for text in (current['title'], current.get('about') or ''):
        match = re.search(r'\bsplit\s+(?:with|w/)\s*([^\n\r)\]]+)', text, re.I)
        if match:
            name = match[1].strip()
            if key(name) and key(name) not in own:
                partners[key(name)] = name
                break
    if not partners:
        for track in album['trackinfo']:
            name = track.get('artist')
            if name and key(name) not in own:
                partners[key(name)] = name
    return list(partners.values())


def check_page(edition, album, band, media, by_name=None):
    current = album['current']
    tracks = album['trackinfo']
    released = parsedate_to_datetime(current['release_date']).date()
    if (album.get('album_is_preorder') or album['item_type'] != 'album'
            or album['url'] != edition['url'] or album['id'] != edition['album_id']
            or current['title'] != edition['title'] or key(album['artist']) != key(edition['artist'])
            or released.isoformat() != edition['date'] or not tracks
            or len(tracks) != edition['track_count'] or not album.get('art_id')):
        return None
    if any(not t.get('file') or not t.get('duration') for t in tracks):
        return None
    seconds = sum(t['duration'] for t in tracks)
    title = current['title']
    partners = []
    if re.search(r'\bsplit\b', title, re.I) or re.search(r'\bsplit (?:with|w/)', current.get('about') or '', re.I):
        kind = 'split'
        partners = split_partners(album, band)
    elif re.search(r'\b(compilation|discography)\b', title, re.I):
        kind = 'comp'
    elif re.search(r'\b(demo|ep)\b', title, re.I):
        kind = 'ep'
    elif len(tracks) >= 7 or seconds >= 1500:
        kind = 'lp'
    elif len(tracks) >= 3 or seconds >= 540:
        kind = 'ep'
    else:
        kind = 'single'
    links = []
    for name in partners:
        matches = (by_name or {}).get(key(name), set()) - {band['slug']}
        links.append(dict(name=name, slug=next(iter(matches)) if len(matches) == 1 else None))
    art = int(album['art_id'])
    for old in band.get('releases') or []:
        if old.get('source') == edition['url']:
            if old.get('listen') or old.get('year') != released.year:
                return None
            continue
        cover = (old.get('cover') or {}).get('url') or ''
        if re.search(fr'/a0*{art}_', cover):
            return None
    cover = f'https://f4.bcbits.com/img/a{art:010d}_10.jpg'
    width, height = media(cover, tracks)
    listen = dict(url=edition['url'], platform='bandcamp', embed=dict(type='bandcamp', album=album['id']))
    return dict(title=current['title'], year=released.year, type=kind, source=edition['url'],
                cover=dict(url=cover, width=width, height=height), listen=listen, with_links=links, **{'with': partners})


def check_media(cover, tracks):
    from urllib.request import build_opener, HTTPRedirectHandler, Request

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    client = build_opener(NoRedirect)
    with client.open(cover, timeout=15) as response:
        with Image.open(io.BytesIO(response.read(8_000_000))) as image:
            size = image.size
            image.verify()
    if min(size) < 500:
        raise ValueError('small cover')
    for track in tracks:
        url = track['file']['mp3-128']
        if not re.fullmatch(r'https://t\d+\.bcbits\.com/stream/[^\s]+', url):
            raise ValueError('unexpected audio host or path')
        with client.open(Request(url, headers={'Range': 'bytes=0-2047'}), timeout=15) as response:
            if response.headers.get_content_maintype() != 'audio' or len(response.read(2048)) != 2048:
                raise ValueError('audio unavailable')
    return size


def render(original, record):
    """Preserve existing catalogue values outside the new release or its empty listen field."""
    band = yaml.safe_load(original)
    releases = band['releases']
    for old in releases:
        if old.get('source') == record['source']:
            if old.get('listen') or key(old['title']) != key(record['title']):
                raise ValueError('conflicting release')
            old['listen'] = record['listen']
            break
    else:
        releases.append(record)
    text = yaml.dump(band, Dumper=getattr(yaml, 'CSafeDumper', yaml.SafeDumper),
                     sort_keys=False, allow_unicode=True, width=100000)
    if yaml.safe_load(text) != band:
        raise ValueError('could not preserve band data')
    return text


def catalogued(edition):
    for slug in edition['bands']:
        if not re.fullmatch('[a-z0-9-]+', slug):
            return False
        path = ROOT/'data/bands'/f'{slug}.yaml'
        if not path.exists():
            return False
        band = yaml.load(path.read_text(), Loader=getattr(yaml, 'CSafeLoader', yaml.SafeLoader))
        for record in band.get('releases') or []:
            listen = record.get('listen') or {}
            embed = listen.get('embed') or {}
            if listen.get('url') and (
                canonical(edition['url']) in (canonical(listen['url']), canonical(record.get('source')))
                or (embed.get('type') == 'bandcamp' and embed.get('album') == edition['album_id'])
            ):
                break
        else:
            return False
    return True


def verify(folder, browser):
    report = json.loads((folder/'report.json').read_text())
    today = datetime.now(timezone.utc).date()
    changes = []
    errors = []
    source = folder/'previous.json'
    previous = json.loads(source.read_text()) if source.exists() else {}
    history = previous.get('history', {})
    before = {k: (v['status'], v['edition']['date']) for k, v in history.items()}
    decisions = json.loads(Path(__file__).with_name('release_decisions.json').read_text())
    work = release_history.prepare(history, report, today.isoformat(), previous.get('prs', {}),
                                   decisions, catalogued)
    by_name = None
    for lead in grouped(work):
        if len(lead['bands']) != 1:
            continue
        slug = lead['bands'][0]
        if not re.fullmatch('[a-z0-9-]+', slug):
            continue
        path = ROOT/'data/bands'/f'{slug}.yaml'
        if not path.exists():
            continue
        original = path.read_text()
        band = yaml.safe_load(original)
        edition = candidate(lead, band, today)
        if not edition:
            continue
        entry = history[str(edition['album_id'])]
        try:
            page = browser.new_page(locale='en-US')
            try:
                page.goto(edition['url'], wait_until='domcontentloaded')
                data = page.locator('[data-tralbum]').first.get_attribute('data-tralbum', timeout=20000)
            finally:
                page.close()
            album_data = json.loads(data)
            if album_data.get('album_is_preorder'):
                entry['status'] = 'preorder'
                continue
            if by_name is None:
                loader = getattr(yaml, 'CSafeLoader', yaml.SafeLoader)
                by_name = Catalogue(yaml.load(p.read_text(), Loader=loader)
                                    for p in (ROOT/'data/bands').glob('*.yaml')).by_name
            record = check_page(edition, album_data, band, check_media, by_name)
            if not record:
                continue
            album = int(edition['album_id'])
            (folder/f'{album}.yaml').write_text(render(original, record))
            entry['status'] = 'verified'
            changes.append(dict(slug=slug, album=album, url=edition['url'], tracks=edition['track_count']))
        except Exception as error:
            entry['status'] = 'failed'
            errors.append(f'{slug}: {type(error).__name__}')
    report.update(verified=changes, verification_errors=errors, history=history,
                  updates=release_history.updates(history, before))
    (folder/'report.json').write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print('Verified', changes, 'Errors', errors)
    return bool(errors)


def launch(pw):
    return pw.chromium.launch(channel='chromium', args=['--disable-blink-features=AutomationControlled'])


if __name__ == '__main__':
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = launch(pw)
        failed = verify(Path(sys.argv[1]), browser)
        browser.close()
        sys.exit(int(failed))
