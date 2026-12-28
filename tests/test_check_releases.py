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


class VerifyReleases(unittest.TestCase):
    def setUp(self):
        self.band = band('a')
        self.row = dict(item(host='a'), itemUrl='https://a.bandcamp.com/album/new',
                        trackCount=3, isAlbumPreorder=False)
        self.album = dict(current=dict(title='New', release_date='20 Dec 2026 00:00:00 GMT'),
                          artist='a', item_type='album', id=1, art_id=10, url=self.row['itemUrl'],
                          trackinfo=[dict(title=str(i), duration=121, file={'mp3-128': 'audio'})
                                     for i in range(3)])

    def candidate(self):
        from scripts.verify_releases import candidate
        edition = Catalogue([self.band]).match(self.row)
        if edition:
            return candidate(dict(edition, editions=[edition]), self.band, date(2026, 12, 22))

    def test_incomplete_stream_has_review_reason(self):
        from scripts.verify_releases import check_page
        self.album['trackinfo'][0]['file'] = None
        entry = {}
        self.assertIsNone(check_page(self.candidate(), self.album, self.band, None, entry=entry))
        self.assertEqual(entry['review'], 'incomplete track stream')

    def test_label_release_without_known_profile(self):
        self.band.update(links=[], status='inactive')
        self.row['itemUrl'] = 'https://label.bandcamp.com/album/new'
        self.assertEqual(self.candidate()['url'], self.row['itemUrl'])

    def test_require_artist_name_and_release_date(self):
        for changes in (dict(albumArtist='someone else'),
                        dict(isAlbumPreorder=True), dict(releaseDate='2027-01-03')):
            with self.subTest(changes=changes):
                original = self.row
                self.row = dict(original, **changes)
                self.assertIsNone(self.candidate())
                self.row = original

    def test_split_with_partner_outside_catalogue(self):
        from scripts.verify_releases import check_page
        title = 'little towns, big hearts (Split with The Let Downs)'
        self.row['title'] = title
        self.album['current'].update(title=title, about='A Split With The Let Downs')
        self.album['trackinfo'][2]['artist'] = 'The Let Downs'
        edition = self.candidate()
        self.assertIsNotNone(edition)
        record = check_page(edition, self.album, self.band, lambda *_: (800, 800))
        self.assertEqual(record['type'], 'split')
        self.assertEqual(record['with'], ['The Let Downs'])
        self.assertEqual(record['with_links'], [dict(name='The Let Downs', slug=None)])
        self.assertEqual(record['listen']['url'], self.row['itemUrl'])
        linked = check_page(edition, self.album, self.band, lambda *_: (800, 800),
                            {'theletdowns': {'the-let-downs'}})
        self.assertEqual(linked['with_links'][0]['slug'], 'the-let-downs')

    def test_live_ep_from_catalogued_artist(self):
        from scripts.verify_releases import check_page
        title = 'This Exhaustion Sessions! (Full Ep Live at Casa Verde)'
        self.band['status'] = 'inactive'
        self.row['title'] = title
        self.album['current']['title'] = title
        self.album['trackinfo'][0]['title'] = 'Song - Live Version'
        record = check_page(self.candidate(), self.album, self.band, lambda *_: (800, 800))
        self.assertEqual(record['type'], 'ep')

    def test_reject_incomplete_or_conflicting_album(self):
        from scripts.verify_releases import check_page
        for changes in (dict(id=2), dict(artist='b'), dict(album_is_preorder=True),
                        dict(trackinfo=self.album['trackinfo'][:2]),
                        dict(trackinfo=[dict(t, file=None) for t in self.album['trackinfo']])):
            with self.subTest(changes=changes):
                self.assertIsNone(check_page(self.candidate(), dict(self.album, **changes),
                                             self.band, self.fail))

    def test_preorder_upgrade_holds_conflicting_dates_for_review(self):
        import yaml
        from scripts.verify_releases import check_page, render
        record = check_page(self.candidate(), self.album, self.band, lambda *_: (800, 800))
        for year, day, reason in [(2025, None, 'release year differs from catalogue'),
                                  (2026, '2026-12-19', 'release date differs from catalogue')]:
            with self.subTest(year=year, day=day):
                self.band = band('a')
                self.band['releases'].append(dict(title='New', source=self.row['itemUrl'],
                                                   year=year, release_date=day, listen=None))
                entry = {}
                self.assertIsNone(check_page(self.candidate(), self.album, self.band, self.fail, entry=entry))
                self.assertEqual(entry['review'], reason)
                with self.assertRaisesRegex(ValueError, 'conflicting release'):
                    render(yaml.safe_dump(self.band), record)

    def test_new_release_and_preorder_upgrade(self):
        import yaml
        from scripts.verify_releases import check_page, render
        for upgrade in (False, True):
            with self.subTest(upgrade=upgrade):
                original = band('a')
                if upgrade:
                    original['releases'].append(dict(title='New', source=self.row['itemUrl'],
                                                     type='ep', year=2026, listen=None))
                self.band = original
                record = check_page(self.candidate(), self.album, self.band, lambda *_: (800, 800))
                result = yaml.safe_load(render(yaml.safe_dump(original), record))
                self.assertEqual(len(result['releases']), 2)
                self.assertEqual(result['releases'][0], original['releases'][0])
                self.assertEqual(result['releases'][1]['release_date'], '2026-12-20')
                self.assertEqual(result['releases'][1]['listen']['embed']['album'], 1)
                self.assertIsNone(Catalogue([result]).match(self.row))


class ReleaseHistory(unittest.TestCase):
    def setUp(self):
        from scripts import release_history
        self.history = {}
        self.module = release_history
        self.edition = Catalogue([band('a')]).match(dict(item(), isAlbumPreorder=False, trackCount=3))
        self.report = dict(leads=[dict(editions=[self.edition])])

    def run_scan(self, report, today='2026-12-22', prs=None, decisions=None, known=False):
        before = {k: (v['status'], v['edition']['date']) for k, v in self.history.items()}
        work = self.module.prepare(self.history, report, today, prs or {}, decisions or {}, lambda _: known)
        return work, self.module.updates(self.history, before)

    def test_summary_skips_known_releases_and_groups_editions(self):
        from scripts.verify_releases import candidate_issue, review_lines
        from scripts.check_releases import grouped
        lead = grouped([dict(self.edition, title='Split')])[0]
        self.assertIsNone(candidate_issue(lead, band('a')))
        lead['date'] = '2025-01-01'
        self.assertEqual(candidate_issue(lead, band('a')), 'same title, check edition')
        self.edition['title'] = 'a - New'
        self.run_scan(self.report)
        row = self.history['1']
        row['review'] = candidate_issue(grouped([self.edition])[0], band('a'))
        self.history['2'] = dict(row, edition=dict(self.edition, album_id=2))
        self.history['3'] = dict(row, status='merged', edition=dict(self.edition, album_id=3, title='Other'))
        self.assertEqual(review_lines(self.history), ['a - New: check artist credit or album URL'])
        row.update(status='failed', review='HTTP 403')
        self.run_scan(self.report)
        self.assertNotIn('review', row)

    def test_only_new_album_ids_reported(self):
        work, updates = self.run_scan(self.report)
        self.assertEqual(len(work), 1)
        self.assertEqual(updates[0]['status'], 'pending')
        self.assertEqual(self.run_scan(self.report), ([], []))
        self.report['leads'][0]['editions'].append(dict(self.edition, album_id=42))
        work, updates = self.run_scan(self.report)
        self.assertEqual([u['album_id'] for u in updates], [42])
        self.assertEqual(len(work), 1)

    def test_restore_report_before_history_was_enabled(self):
        self.history = self.module.restore(dict(self.report, verified=[], verification_errors=[]))
        work, updates = self.run_scan(dict(leads=[]))
        self.assertEqual(len(work), 1)
        self.assertEqual(updates, [])
        self.assertEqual(self.run_scan(self.report), ([], []))

    def test_preorder_due_after_disappearing_from_discover(self):
        self.edition.update(date='2027-01-27', preorder=True)
        work, updates = self.run_scan(self.report)
        self.assertEqual(work, [])
        self.assertEqual(updates[0]['status'], 'preorder')
        self.assertEqual(self.run_scan(dict(leads=[])), ([], []))
        work, updates = self.run_scan(dict(leads=[]), today='2027-01-27')
        self.assertFalse(work[0]['preorder'])
        self.assertEqual(updates[0]['status'], 'pending')

    def test_failed_checks_and_missing_pr_are_retried(self):
        self.run_scan(self.report)
        for state in ('failed', 'verified'):
            self.history['1']['status'] = state
            work, _ = self.run_scan(dict(leads=[]))
            self.assertEqual(len(work), 1)

    def test_revisit_pending_label_release_once(self):
        self.history['1'] = dict(edition=self.edition, status='pending', verifier=3,
                                 review='unconfirmed Bandcamp profile')
        self.assertEqual(self.run_scan(dict(leads=[]))[0], [self.edition])
        self.assertEqual(self.run_scan(self.report), ([], []))

    def test_pr_lifecycle(self):
        for final in ('merged', 'closed'):
            self.history = {}
            self.run_scan(self.report)
            for status in ('open', final):
                prs = {'1': dict(status=status, pr=10)}
                work, updates = self.run_scan(dict(leads=[]), prs=prs)
                self.assertEqual(work, [])
                self.assertEqual(updates[0]['status'], status)
                self.assertEqual(self.run_scan(self.report, prs=prs), ([], []))
            self.assertEqual(self.run_scan(self.report), ([], []))

    def test_terminal_decisions(self):
        for status in ('catalogued', 'rejected'):
            self.history = {}
            work, updates = self.run_scan(self.report, decisions={'1': status})
            self.assertEqual(work, [])
            self.assertEqual(updates[0]['status'], status)
            self.assertEqual(self.run_scan(self.report), ([], []))

    def test_catalogue_change_resolves_pending(self):
        self.run_scan(self.report)
        work, updates = self.run_scan(dict(leads=[]), known=True)
        self.assertEqual(work, [])
        self.assertEqual(updates[0]['status'], 'catalogued')

    def test_existing_preorder_is_tracked_silently_until_due(self):
        self.edition.update(date='2027-01-27', preorder=True, awaiting_stream=True)
        self.assertEqual(self.run_scan(self.report), ([], []))
        self.assertEqual(self.history['1']['status'], 'preorder')
        work, _ = self.run_scan(dict(leads=[]), today='2027-01-28')
        self.assertEqual(len(work), 1)
