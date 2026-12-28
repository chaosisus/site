import asyncio
import contextlib
import html
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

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

    def test_youtube_watch_videos_links_supply_ids_without_embed_metadata(self):
        url = 'https://www.youtube.com/watch_videos?video_ids=abcdefghijk,lmnopqrstuv'
        self.assertEqual(checker.video_ids({'url': url}), (['abcdefghijk', 'lmnopqrstuv'], []))

    def test_youtube_embed_restrictions_share_a_category(self):
        age = checker.yt_video_result({'contentDetails': {'contentRating': {'ytRating': 'ytAgeRestricted'}}})
        disabled = checker.yt_video_result({'status': {'embeddable': False}})
        private = checker.yt_video_result({'status': {'embeddable': False, 'privacyStatus': 'private'}})
        self.assertEqual(age, checker.dead('Embedding unavailable'))
        self.assertEqual(disabled, age)
        self.assertEqual(private, checker.dead('YouTube video removed or private'))

    def test_youtube_distinguishes_empty_allow_and_block_lists(self):
        def result(restrictions):
            return checker.yt_video_result({'status': {'embeddable': True},
                                            'contentDetails': {'regionRestriction': restrictions}})
        self.assertEqual(result({'blocked': []}), checker.OK)
        self.assertEqual(result({'allowed': []}).state, 'dead')
        self.assertEqual(result({'blocked': ['DE']}).state, 'unknown')

    def test_archive_requires_the_configured_files(self):
        payload = {'files': [{'name': 'one.flac'}, {'name': 'two.flac', 'private': 'true'}]}
        self.assertEqual(checker.archive_result(200, payload, ['one.flac']), checker.OK)
        self.assertEqual(checker.archive_result(200, payload, ['one.flac', 'two.flac']).state, 'dead')
        self.assertEqual(checker.archive_result(429, {}, ['one.flac']).state, 'unknown')

    def test_proposal_selection_skips_previous_pull_request_branches(self):
        ids = [f'{n:020x}' for n in range(4)]
        rows = [dict(id=ident, replacement=(i % 2 == 0), slug='test', section='releases')
                for i, ident in enumerate(ids)]
        removal = dict(id='f' * 20, slug='another')
        prs, _ = link_review.select_proposals(rows, [removal], {f'link-check/{ids[0]}'})
        self.assertEqual(prs, [{'id': ids[2], 'slug': 'test'}, removal])

    def test_issues_follow_each_category_and_error_across_full_runs(self):
        error = ('photo', 'HTTP 404')
        first = dict(id='a' * 20, slug='test', title='photo', section='photo',
                     url='https://example.test/first.png', detail='HTTP 404', replacement=True)
        second = dict(first, id='b' * 20, url='https://example.test/second.png')
        denied = dict(first, id='c' * 20, detail='HTTP 403')
        age = dict(first, id='d' * 20, section='releases', title='Album', detail='Age restricted')
        live = dict(age, id='f' * 20, section='live', title='Live set')
        limited = dict(first, id='e' * 20, detail='HTTP 429')
        report = dict(findings=[first, second, age, live], unverified_links=[denied], throttled=[limited],
                      full_scan=True, catalogue={})
        run = 'https://example.test/run'
        with tempfile.TemporaryDirectory() as work:
            out = Path(work)
            catalogue = out / 'catalogue'
            catalogue.mkdir()
            report_path = out / 'report.json'
            report_path.write_text(json.dumps(report))
            stored = {}

            def gh(*args):
                command = args[:2]
                if command == ('issue', 'create'):
                    body = Path(args[-1]).read_text()
                    group, _ = link_review.issue_state(body)
                    self.assertNotIn(group, stored)
                    stored[group] = dict(number=len(stored) + 1, body=body, state='open')
                elif command == ('issue', 'edit'):
                    body = Path(args[-1]).read_text()
                    group, _ = link_review.issue_state(body)
                    stored[group]['body'] = body
                elif command in (('issue', 'close'), ('issue', 'reopen')):
                    issue = next(issue for issue in stored.values() if issue['number'] == int(args[2]))
                    issue['state'] = 'closed' if command[1] == 'close' else 'open'
                else:
                    self.fail(f'unexpected GitHub command {args}')
                return ''

            def list_issues(_):
                return {group: (issue, link_review.issue_state(issue['body'])[1])
                        for group, issue in stored.items()}

            def reconcile(**updates):
                report_path.write_text(json.dumps(dict(report, **updates)))
                link_review.reconcile(out, 'owner/repo', run, catalogue)

            with (patch.object(link_review, 'gh', side_effect=gh) as commands,
                  patch.object(link_review, 'list_issues', side_effect=list_issues),
                  contextlib.redirect_stdout(io.StringIO())):
                reconcile()
                self.assertEqual(set(stored), {error, ('photo', 'HTTP 403'), ('youtube', 'Age restricted')})
                self.assertEqual(link_review.issue_state(stored['youtube', 'Age restricted']['body'])[1], {age['id']})
                self.assertIn(first['url'], stored[error]['body'])
                self.assertIn('Replacement candidate found', stored[error]['body'])
                number = stored[error]['number']
                stored[error]['body'] += '\nManual review notes'

                commands.reset_mock()
                reconcile()
                commands.assert_not_called()
                reconcile(findings=[age], throttled=[dict(first, detail='HTTP 429')])
                self.assertEqual(link_review.issue_state(stored[error]['body'])[1], {first['id']})
                self.assertIn('Manual review notes', stored[error]['body'])
                self.assertEqual(stored[error]['state'], 'open')

                reconcile(findings=[], unverified_links=[], throttled=[], full_scan=False)
                self.assertEqual(stored[error]['state'], 'open')
                reconcile(findings=[], unverified_links=[], throttled=[])
                self.assertTrue(all(issue['state'] == 'closed' for issue in stored.values()))
                reconcile(findings=[first], unverified_links=[], throttled=[])
                self.assertEqual(stored[error]['number'], number)
                self.assertEqual(stored[error]['state'], 'open')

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

    def test_scan_groups_only_dead_live_links_into_one_band_removal(self):
        release_id, dead_one, dead_two, age_restricted, healthy = (
            'aaaaaaaaaaa', 'bbbbbbbbbbb', 'ccccccccccc', 'ddddddddddd', 'eeeeeeeeeee')

        def watch(ident):
            return f'https://www.youtube.com/watch?v={ident}'

        live = [dict(title=f'Live {i}', url=watch(ident)) for i, ident in
                enumerate([dead_one, dead_two, age_restricted, healthy])]
        release = dict(title='Album', listen=dict(url=watch(release_id), platform='youtube'))
        band = dict(slug='test', name='Test', releases=[release], live=live)
        removed = checker.dead('YouTube video removed or private')
        videos = {release_id: removed, dead_one: removed, dead_two: removed, healthy: checker.OK,
                  age_restricted: checker.yt_video_result({
                      'contentDetails': {'contentRating': {'ytRating': 'ytAgeRestricted'}}
                  })}
        with tempfile.TemporaryDirectory() as work:
            catalogue = Path(work) / 'bands'
            catalogue.mkdir()
            path = catalogue / 'test.yaml'
            path.write_text(yaml.safe_dump(band))
            args = SimpleNamespace(band=None, catalogue=catalogue, out=Path(work) / 'report')
            with (patch.object(checker, 'youtube_catalogue', return_value=(videos, {})),
                  contextlib.redirect_stdout(io.StringIO())):
                asyncio.run(checker.scan(args, None, None))
            report = json.loads((args.out / 'report.json').read_text())
            removal, = report['removals']
            self.assertEqual(len(removal['links']), 2)
            proposal = args.out / removal['id']
            self.assertEqual(yaml.safe_load((proposal / path.name).read_text()), dict(band, live=live[2:]))
            body = (proposal / 'body.md').read_text()
            self.assertIn(watch(dead_one), body)
            self.assertIn(watch(dead_two), body)
            groups = link_review.report_groups(report, {})
            self.assertEqual(set(groups), {('youtube', removed.detail)})
            self.assertEqual([row['url'] for row in groups['youtube', removed.detail].values()], [watch(release_id)])
            self.assertEqual(yaml.safe_load(path.read_text()), band)

    def test_photo_retries_transport_and_accepts_a_mislabeled_image(self):
        image = io.BytesIO()
        Image.new('RGB', (160, 160)).save(image, 'JPEG')
        self.assertEqual(checker.image_check(0, 'Connection timed out', b''),
                         checker.unknown('request failed', 'Connection timed out'))
        self.assertEqual(checker.image_check(200, 'text/html', b'<html>Access denied</html>'),
                         checker.unknown('response could not be verified as an image', 'Response type: text/html'))

        for first in [(0, 'Connection timed out', b''), (200, 'text/html', b'<html>Try again</html>')]:
            with self.subTest(first=first[0]):
                get = AsyncMock(side_effect=[first, (200, 'application/octet-stream', image.getvalue())])

                async def run():
                    http = SimpleNamespace(get=get)
                    audit = checker.Audit(http, None, {}, {})
                    with patch.object(checker.asyncio, 'sleep', return_value=None):
                        return await audit.photo('https://image.test/pic')

                self.assertEqual(asyncio.run(run()), checker.OK)
                self.assertEqual(get.await_count, 2)

    def test_photo_checks_site_hosted_images_from_the_checkout(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            path = root / 'static/images/band.jpg'
            path.parent.mkdir(parents=True)
            Image.new('RGB', (160, 160)).save(path)
            http = SimpleNamespace(get=AsyncMock())
            with patch.object(checker, 'ROOT', root):
                result = asyncio.run(checker.Audit(http, None, {}, {}).photo('/images/band.jpg'))
            self.assertEqual(result, checker.OK)
            http.get.assert_not_awaited()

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
                args.previous_photos = out / 'failed-photos.json'
                asyncio.run(checker.scan(args, Http(), Bandcamp()))
                first = json.loads((out / 'report.json').read_text())
                self.assertEqual([row['section'] for row in first['findings']], ['releases'])
                self.assertEqual(json.loads(args.previous_photos.read_text()),
                                 [checker.target_id('test', 'photo', {}, current)])
                asyncio.run(checker.scan(args, Http(), Bandcamp()))
            report = json.loads((out / 'report.json').read_text())
            self.assertEqual(len(report['findings']), 2)
            self.assertEqual(set(report['coverage']), {'photo', 'youtube'})
            self.assertEqual(report['coverage']['photo'], {'ok': 0, 'dead': 1, 'unknown': 0})
            self.assertEqual([row['slug'] for row in report['throttled']], ['uncertain'])
            self.assertEqual(report['unverified_links'], [])
            replacement, issue = sorted(report['findings'], key=lambda row: row['section'])
            preview = (out / replacement['id'] / 'body.md').read_text()
            self.assertIn(f'![Proposed profile photo]({new_url})', preview)
            self.assertIn(source, preview)
            changed = yaml.safe_load((out / replacement['id'] / 'test.yaml').read_text())
            self.assertEqual(changed.pop('photo')['url'], new_url)
            self.assertEqual(changed, {key: value for key, value in band.items() if key != 'photo'})
            self.assertFalse(issue['replacement'])
            self.assertEqual(path.read_text(), original)
