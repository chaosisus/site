import unittest
from datetime import date

from scripts.check_releases import Catalogue, follow_list, scan


def band(name, status='active'):
    return dict(name=name, slug=name, status=status,
                links=[dict(label='Bandcamp', url=f'https://{name}.bandcamp.com')],
                releases=[dict(title='Split', year=2026, **{'with': ['b' if name == 'a' else 'a']},
                               listen=dict(url=f'https://{name}.bandcamp.com/album/split'))])


def item(artist='a', host='label', title='New'):
    return dict(itemId=1, title=title, albumArtist=artist, bandName='Label',
                itemUrl=f'https://{host}.bandcamp.com/album/split?from=discover_page',
                releaseDate='2026-12-20 00:00:00 UTC')


class ReleaseWatch(unittest.TestCase):
    def test_split_editions(self):
        a, b = band('a'), band('b')
        self.assertIsNone(Catalogue([a,b]).match(item('a and b', 'a')))
        b['releases'] = []
        self.assertEqual(Catalogue([a,b]).match(item('a x b', 'a'))['bands'], ['b'])

    def test_label_alias_and_inactive(self):
        a = band('a', 'inactive')
        a['aka'] = ['Other Name']
        lead = Catalogue([a]).match(item('Other Name', title='Split'))
        self.assertFalse(lead['active'])
        self.assertEqual(lead['same_title'], ['a'])
        self.assertEqual(lead['profile_matches'], [])

    def test_album_id(self):
        a = band('a')
        a['releases'][0]['listen']['embed'] = dict(type='bandcamp', album=1)
        self.assertIsNone(Catalogue([a]).match(item()))

    def test_follow_list(self):
        a, b, c = band('a'), band('b'), band('c', 'inactive')
        a['releases'].append(dict(listen=dict(url='https://label.bandcamp.com/album/test')))
        groups = follow_list([a,b,c], lambda u: None if 'b.bandcamp' in u else ['punk'])
        self.assertEqual(groups['follow'][0]['sampled'], 1)
        self.assertEqual(groups['unknown'][0]['slug'], 'b')
        self.assertEqual(sum(map(len, groups.values())), 2)

    def test_cursor_window_and_dedup(self):
        def read(tag, cursor, n):
            if not n:
                return dict(results=[item(), dict(item(), releaseDate='2020-01-01')], cursor='more')
            self.assertEqual(cursor, 'more')
            return dict(results=[dict(item(), releaseDate='2020-01-01')], cursor='more')
        report = scan(Catalogue([band('a')]), ['x','y'], date(2026,12,15), 2, read)
        self.assertEqual(report['errors'], {})
        self.assertEqual(len(report['leads']), 1)
        self.assertEqual(report['leads'][0]['editions'][0]['tags'], ['x','y'])

    def test_group_editions(self):
        def read(tag, cursor, n):
            return dict(results=[item(), dict(item(host='label2'), itemId=2)])
        report = scan(Catalogue([band('a')]), ['x'], date(2026,12,15), 1, read)
        self.assertEqual(len(report['leads']), 1)
        self.assertEqual(len(report['leads'][0]['editions']), 2)

    def test_rate_limit(self):
        def read(tag, cursor, n):
            raise RuntimeError('HTTP 429')
        report = scan(Catalogue([]), ['x','y'], date.today(), 1, read)
        self.assertEqual(report['skipped'], ['y'])
        self.assertIn('x', report['errors'])
