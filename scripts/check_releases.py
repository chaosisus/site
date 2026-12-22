"""Find Bandcamp releases for catalogue bands. Writes local review reports only.

Run with Python 3.11+, PyYAML and Playwright (playwright install chromium).
Use --replay to recheck saved pages offline. --follow-list also reads the
local pipeline cache, which isn't required for the scheduled Discover check.
"""
import argparse
import json
import re
import sys
import unicodedata
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[1]
TAGS = ('skramz', 'screamo', 'emoviolence', 'emocrust', 'emo-violence', 'emo-crust')


def key(value):
    return ''.join(c for c in unicodedata.normalize('NFKD', value.casefold()) if c.isalnum())


def canonical(url):
    parts = urlsplit(url or '')
    return (parts.hostname or '') + parts.path.rstrip('/')


def profiles(band):
    for field in ('links', 'sources'):
        for link in band.get(field) or []:
            if link['label'].lower() == 'bandcamp' and link.get('url'):
                yield canonical(link['url']).split('/')[0]


class Catalogue:
    def __init__(self, bands):
        self.by_name = defaultdict(set)
        self.by_host = defaultdict(set)
        self.known = defaultdict(set)
        self.status = {}
        self.titles = defaultdict(set)
        self.awaiting_stream = defaultdict(set)
        self.splits = defaultdict(set)
        for band in bands:
            slug = band['slug']
            self.status[slug] = band.get('status')
            for name in [band['name'], *(band.get('aka') or [])]:
                if key(name):
                    self.by_name[key(name)].add(slug)
            for host in profiles(band):
                self.by_host[host].add(slug)
            for release in band.get('releases') or []:
                self.titles[slug].add(key(release['title']))
                for partner in release.get('with') or []:
                    self.splits[slug].add((key(partner), str(release.get('year'))))
                listen = release.get('listen') or {}
                if not listen and release.get('source') and release.get('type') in ('ep', 'lp'):
                    self.awaiting_stream[slug].add(canonical(release['source']))
                embed = listen.get('embed') or {}
                if embed.get('type') == 'bandcamp' and embed.get('album'):
                    self.known[slug].add(str(embed['album']))
                for url in (listen.get('url'), release.get('source')):
                    if url:
                        self.known[slug].add(canonical(url))

    def match(self, row):
        artist = row.get('albumArtist') or row.get('bandName') or ''
        host = urlsplit(row['itemUrl']).hostname
        owners = self.by_host.get(host, set())
        names = self.by_name.get(key(artist), set())
        # Preserve names containing "and" or "/" before trying split credits.
        matches = names & owners or names or owners
        if not names:
            parts = re.split(r'\s+(?:and|x|&|vs\.?)\s+|\s*[/+]+\s*', artist, flags=re.I)
            if len(parts) > 1:
                matches = owners.union(*(self.by_name.get(key(p), set()) for p in parts))
        url = canonical(row['itemUrl'])
        missing = [s for s in sorted(matches) if not self.known[s].intersection({url, str(row['itemId'])})
                   or url in self.awaiting_stream[s]]
        # Split partners often publish separate editions with different album IDs.
        represented = matches.difference(missing)
        if represented:
            year = row['releaseDate'][:4]
            missing = [s for s in missing if not any(
                (key(part), year) in self.splits[s] and self.by_name.get(key(part), set()) & represented
                for part in re.split(r'\s+(?:and|x|&|vs\.?)\s+|\s*[/+]+\s*', artist, flags=re.I))]
        if not missing:
            return None
        return dict(album_id=row['itemId'], track_count=row.get('trackCount'),
                    awaiting_stream=all(url in self.awaiting_stream[s] for s in missing),
                    artist=artist, title=row['title'], url='https://' + url,
                    date=row['releaseDate'][:10], preorder=row.get('isAlbumPreorder'),
                    bands=missing, active=any(self.status[s] == 'active' for s in missing),
                    same_title=[s for s in missing if key(row['title']) in self.titles[s]],
                    profile_matches=sorted(owners.intersection(missing)))


def follow_list(bands, cached_tags):
    """Use only the band's own album pages. Label tags can differ from artist tags."""
    groups = defaultdict(list)
    for band in bands:
        if band.get('status') != 'active':
            continue
        hosts = sorted(set(profiles(band)))
        seen = {}
        for release in band.get('releases') or []:
            url = (release.get('listen') or {}).get('url') or ''
            if urlsplit(url).hostname in hosts and '/album/' in url:
                seen[url] = cached_tags(url)
        sampled = [tags for tags in seen.values() if tags is not None]
        hits = sum(bool(set(tags).intersection(TAGS)) for tags in sampled)
        if not hosts:
            group = 'no_profile'
        elif not sampled:
            group = 'unknown'
        elif not hits:
            group = 'follow'
        elif hits < len(sampled):
            group = 'mixed'
        else:
            group = 'tagged'
        groups[group].append(dict(slug=band['slug'], profiles=['https://' + h for h in hosts],
                                  sampled=len(sampled), tagged=hits, uncached=len(seen)-len(sampled)))
    return groups


def fetch(page, tag, cursor):
    body = dict(category_id=0, tag_norm_names=[tag], geoname_id=0, slice='new',
                time_facet_id=None, cursor=cursor, size=60, include_result_types=['a'])
    status, text = page.evaluate("""async body => {
        const r = await fetch('/api/discover/1/discover_web', {method:'POST',
          headers:{'Content-Type':'application/json'}, body:JSON.stringify(body),
          signal:AbortSignal.timeout(25000)});
        return [r.status, await r.text()]
    }""", body)
    if status != 200:
        raise RuntimeError(f'HTTP {status}')
    return json.loads(text)


def grouped(leads):
    # Keep every edition URL for review, even when the titles match.
    groups = {}
    for lead in leads:
        identity = (tuple(lead['bands']), key(lead['title']), lead['date'])
        group = groups.setdefault(identity, dict(bands=lead['bands'], title=lead['title'],
            date=lead['date'], active=lead['active'], same_title=lead['same_title'], editions=[]))
        group['editions'].append(lead)
    return sorted(groups.values(), key=lambda g: (g['active'], g['date']), reverse=True)


def scan(index, tags, since, pages, read):
    leads, coverage, errors = {}, {}, {}
    for tag in tags:
        cursor = '*'
        coverage[tag] = dict(rows=0, pages=0)
        try:
            for n in range(pages):
                data = read(tag, cursor, n)
                rows = data['results']
                if not rows:
                    if not n:
                        raise ValueError('empty first page')
                    break
                dates = [date.fromisoformat(r['releaseDate'][:10]) for r in rows]
                coverage[tag].update(pages=n+1, rows=coverage[tag]['rows']+len(rows),
                                     oldest=min(coverage[tag].get('oldest', '9999-12-31'), min(dates).isoformat()))
                for row, released in zip(rows, dates):
                    if released >= since and (lead := index.match(row)):
                        item = leads.setdefault(str(row['itemId']), dict(**lead, tags=[]))
                        if tag not in item['tags']:
                            item['tags'].append(tag)
                cursor = data.get('cursor')
                # A single backdated upload doesn't mark the end of the window.
                if not cursor or max(dates) < since:
                    break
            else:
                errors[tag] = 'page limit reached before end of window'
        except Exception as exc:
            errors[tag] = str(exc)
            if 'HTTP 429' in str(exc):
                break
    return dict(since=str(since), coverage=coverage, errors=errors,
                skipped=[t for t in tags if t not in coverage],
                leads=grouped(leads.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--quiet', action='store_true', help='print coverage only')
    parser.add_argument('--days', type=int, default=10)
    parser.add_argument('--pages', type=int, default=9)
    parser.add_argument('--tags', nargs='+', default=TAGS, choices=TAGS)
    parser.add_argument('--out', type=Path, default=ROOT/'.cache/release-watch')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--replay', action='store_true')
    mode.add_argument('--resume', action='store_true', help='reuse saved pages from the same UTC day')
    parser.add_argument('--follow-list', action='store_true', help='only build the offline follow list')
    args = parser.parse_args()
    if args.days < 1 or args.pages < 1:
        parser.error('days and pages must be positive')
    bands = [yaml.load(f.read_text(), Loader=getattr(yaml, 'CSafeLoader', yaml.SafeLoader))
             for f in sorted((ROOT/'data/bands').glob('*.yaml'))]
    if not bands:
        parser.error('no catalogue files')
    args.out.mkdir(parents=True, exist_ok=True)
    if args.follow_list:
        sys.path.insert(0, str(ROOT.parent/'pipeline'))
        from pipeline.sources import bandcamp
        def cached_tags(url):
            hit = bandcamp.cached(url)
            if hit and hit.ok:
                record = bandcamp.parse_release_page(hit.body)
                if record.get('id') and record.get('tags'):
                    return record['tags']
        groups = follow_list(bands, cached_tags)
        (args.out/'follow.json').write_text(json.dumps(groups, indent=2))
        print({k:len(v) for k,v in groups.items()})
        return
    since = datetime.now(timezone.utc).date() - timedelta(days=args.days-1)
    index = Catalogue(bands)
    today = datetime.now(timezone.utc).date()
    def read(tag, cursor, n):
        path = args.out / f'{tag}-{n}.json'
        if args.replay or (args.resume and path.exists()):
            saved = json.loads(path.read_text())
            if saved.get('_cursor', cursor) == cursor and (
                args.replay or saved.get('_day') == str(today)
            ):
                return saved
            if args.replay:
                raise ValueError('saved cursor mismatch')
        page.wait_for_timeout(5500)
        data = fetch(page, tag, cursor)
        data.update(_cursor=cursor, _day=str(today))
        path.write_text(json.dumps(data))
        return data

    if args.replay:
        report = scan(index, args.tags, since, args.pages, read)
    else:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chromium')
            page = browser.new_page()
            page.goto('https://bandcamp.com/discover', wait_until='domcontentloaded')
            report = scan(index, args.tags, since, args.pages, read)
            browser.close()
    (args.out/'report.json').write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(report['coverage'], report['errors'], 'skipped', report['skipped'])
    if not args.quiet:
        print_leads(report['leads'])
    return int(bool(report['errors']))


def print_leads(leads):
    for lead in leads:
        print(lead['bands'], lead['title'], lead['date'],
              'same title' if lead['same_title'] else '', len(lead['editions']), 'edition(s)')
        for edition in lead['editions']:
            print(' ', edition['url'])


if __name__ == '__main__':
    sys.exit(main())
