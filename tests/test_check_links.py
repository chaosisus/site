import asyncio
import contextlib
import html
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml
from PIL import Image

from scripts import check_links as checker
from scripts import link_review


def element(attribute, value):
    return f"<div {attribute}='{html.escape(json.dumps(value), quote=True)}'></div>"


class LinkChecks(unittest.TestCase):
    def test_bandcamp_album_and_embed_can_disagree(self):
        tracks = [{'id': 42, 'file': {'format': 'available'}}]
        album = element('data-tralbum', {'id': 12, 'trackinfo': tracks})
        self.assertEqual(checker.camp_album(album, '12', '42'), checker.OK)
        self.assertEqual(checker.camp_album(album, '99', '42').state, 'dead')
        self.assertEqual(checker.camp_embed(element('data-player-data', {'tracks': tracks}),
                                            '42', True), checker.OK)
        restricted = element('data-player-data', {'tracks': tracks, 'subscriber_only': True})
        self.assertEqual(checker.camp_embed(restricted, '42', True).state, 'dead')
        missing = element('data-player-data', {'tracks': [{'id': 42, 'file': None}]})
        self.assertEqual(checker.camp_embed(missing, '42', True).state, 'dead')
        self.assertEqual(checker.camp_status(200, '<title>Client Challenge</title>').state, 'unknown')

    def test_youtube_checks_all_videos_and_playlist(self):
        first, second = 'abcdefghijk', 'lmnopqrstuv'
        playlist = 'OLAK5uy_valid_id'
        listen = dict(url=f'https://www.youtube.com/watch?v={first}',
                      embed=dict(video=first, videos=[second], playlist=playlist))
        ids, playlists = checker.video_ids(listen)
        self.assertEqual(ids, [second, first])
        self.assertEqual(playlists, [playlist])
        blocked = checker.yt_video_result({'status': {'embeddable': False}})
        self.assertEqual(blocked.state, 'dead')
        audit = checker.Audit(None, None, {first: checker.OK, second: blocked},
                              {playlist: (checker.OK, {first, second})})
        self.assertEqual(asyncio.run(audit.youtube(listen)), blocked)

    def test_archive_requires_the_configured_files(self):
        payload = {'files': [{'name': 'one.flac'}, {'name': 'two.flac', 'private': 'true'}]}
        self.assertEqual(checker.archive_result(200, payload, ['one.flac']), checker.OK)
        self.assertEqual(checker.archive_result(200, payload, ['one.flac', 'two.flac']).state, 'dead')
        self.assertEqual(checker.archive_result(429, {}, ['one.flac']).state, 'unknown')

    def test_review_selection_deduplicates_both_closed_and_open_findings(self):
        ids = [f'{n:020x}' for n in range(4)]
        rows = [dict(id=ident, replacement=(i % 2 == 0), slug='test') for i, ident in enumerate(ids)]
        prs, issues, _, _ = link_review.select(rows, {f'link-check/{ids[0]}'},
                                               [f'<!-- catalogue-link:{ids[1]} -->'])
        self.assertEqual(prs, [{'id': ids[2], 'slug': 'test'}])
        self.assertEqual(issues, [ids[3]])

    def test_shared_image_is_confirmed_once_and_recovers_on_retry(self):
        class Http:
            attempts = 0

            async def get(self, url, **kwargs):
                self.attempts += 1
                return (404, '', b'') if self.attempts == 1 else (200, 'image/svg+xml', b'<svg></svg>')

        async def run():
            http = Http()
            audit = checker.Audit(http, None, {}, {})
            with patch.object(checker.asyncio, 'sleep', return_value=None):
                replies = await asyncio.gather(audit.photo('https://image.test/pic'), audit.photo('https://image.test/pic'))
            self.assertEqual(replies, [checker.OK, checker.OK])
            self.assertEqual(http.attempts, 2)

        asyncio.run(run())

    def test_scan_stages_preview_and_preserves_catalogue(self):
        payload = io.BytesIO()
        Image.new('RGB', (250, 200)).save(payload, 'PNG')
        new_url = 'https://f4.bcbits.com/img/123_10.png'
        current = 'https://image.test/404.jpg'
        source = 'https://test.bandcamp.com'
        release = dict(title='Release', year=2000,
                       listen=dict(platform='youtube', url='https://www.youtube.com/watch?v=abcdefghijk'))
        bandcamp_release = dict(title='Another release', year=2001,
                                listen=dict(platform='bandcamp', url=f'{source}/album/another-release',
                                            embed=dict(type='bandcamp', album=123)))
        archive_release = dict(title='Archived release', year=2002,
                               listen=dict(platform='archive', url='https://archive.org/details/test',
                                           embed=dict(type='archive', item='test', files=['one.flac'])))
        band = dict(slug='test', name='Test', links=[dict(url=source)], photo=dict(url=current),
                    releases=[release, bandcamp_release, archive_release])
        unknown = dict(slug='uncertain', name='Uncertain', photo=dict(url='https://image.test/429.jpg'))

        class Http:
            async def get(self, url, **kwargs):
                if url.startswith('https://archive.org/'):
                    raise AssertionError('The scheduled scan should skip Archive streams')
                if url == new_url:
                    return 200, 'image/png', payload.getvalue()
                if url.endswith('429.jpg'):
                    return 429, '', b''
                return 404, '', b''

        class Bandcamp:
            async def page(self, url):
                if url == f'{source}/album/release':
                    return 404, '', url
                if url != source:
                    raise AssertionError('The scheduled scan should only check Bandcamp for a replacement')
                return 200, (f'<div id="band-name-location"><span class="title">Test</span></div>'
                             f'<div class="bio-pic"><a class="popupImage" href="{new_url}"></a></div>'), url

        with tempfile.TemporaryDirectory() as work:
            catalogue = Path(work) / 'bands'
            catalogue.mkdir()
            path = catalogue / 'test.yaml'
            original = yaml.safe_dump(band)
            path.write_text(original)
            (catalogue / 'uncertain.yaml').write_text(yaml.safe_dump(unknown))
            out = Path(work) / 'report'
            args = SimpleNamespace(band=None, catalogue=catalogue, out=out)
            with (patch.object(checker.asyncio, 'sleep', return_value=None),
                  patch.dict(checker.os.environ, {'YOUTUBE_API_KEY': ''}),
                  contextlib.redirect_stdout(io.StringIO())):
                asyncio.run(checker.scan(args, Http(), Bandcamp()))
            report = json.loads((out / 'report.json').read_text())
            self.assertEqual(len(report['findings']), 2)
            self.assertEqual(set(report['coverage']), {'photo', 'youtube'})
            self.assertEqual(report['coverage']['photo'], {'ok': 0, 'dead': 1, 'unknown': 1})
            replacement, issue = sorted(report['findings'], key=lambda row: row['section'])
            preview = (out / replacement['id'] / 'body.md').read_text()
            self.assertIn(f'![Proposed profile photo]({new_url})', preview)
            self.assertIn(source, preview)
            changed = yaml.safe_load((out / replacement['id'] / 'test.yaml').read_text())
            self.assertEqual(changed.pop('photo')['url'], new_url)
            self.assertEqual(changed, {key: value for key, value in band.items() if key != 'photo'})
            self.assertFalse(issue['replacement'])
            self.assertEqual(path.read_text(), original)
