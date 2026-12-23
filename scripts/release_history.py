"""Carry forward Bandcamp album decisions between GitHub Actions runs.

The report tracks editions by album ID. Record permanent review decisions in
release_decisions.json as {"123456": "catalogued", "789001": "rejected"}.
A verified album stays eligible until GitHub confirms a PR exists.
"""
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path


# Revisit pending albums once when verification eligibility changes.
VERIFIER_VERSION = 3


def editions(report):
    return {str(e['album_id']): e for lead in report['leads'] for e in lead['editions']}


def restore(previous):
    if 'history' in previous:
        return previous['history']
    # The last report before history tracking already reviewed these candidates.
    if previous.get('verified') == [] and previous.get('verification_errors') == []:
        return {album: dict(edition=e, status='preorder' if e['preorder'] else 'pending')
                for album, e in editions(previous).items()}
    return {}


def prepare(history, report, today, prs, decisions, catalogued):
    """Retry unfinished work even after Discover stops returning that album."""
    current = editions(report)
    work = []
    for album in sorted(history.keys() | current.keys()):
        old = history.get(album, {})
        entry = history.setdefault(album, {})
        e = current.get(album) or old['edition']
        previous = old.get('edition')
        status = old.get('status')
        entry['edition'] = e
        if album in decisions:
            if decisions[album] not in ('catalogued', 'rejected'):
                raise ValueError(f'Invalid decision for album {album}')
            entry['status'] = decisions[album]
        elif status in ('catalogued', 'rejected', 'merged', 'closed'):
            continue
        elif album in prs:
            entry.update(prs[album])
        elif catalogued(e):
            entry['status'] = 'catalogued'
        elif status == 'open':
            # Missing PR data must never cause a duplicate submission.
            continue
        elif e['date'] > today:
            entry['status'] = 'preorder'
        elif status == 'pending' and entry.get('verifier') == VERIFIER_VERSION and previous and all(
                previous.get(k) == e.get(k) for k in ('date', 'title', 'track_count', 'url', 'bands', 'preorder')):
            continue
        else:
            entry['status'] = 'pending'
            entry.pop('review', None)
            entry['verifier'] = VERIFIER_VERSION
            # The stored preorder flag can be stale. The album page must confirm release.
            work.append(dict(e, preorder=False) if e['preorder'] else e)
    return work


def updates(history, before):
    return [dict(album=album, status=entry['status'], **entry['edition'])
            for album, entry in history.items()
            if before.get(album) != (entry['status'], entry['edition']['date'])
            and not (album not in before and entry['status'] == 'preorder'
                     and entry['edition'].get('awaiting_stream'))]


def github_inputs(folder, repo):
    """Read only reports from this workflow on the repository's main branch."""
    def api(path):
        return subprocess.check_output(['gh', 'api', f'repos/{repo}/{path}'])

    history = {}
    artifacts = json.loads(api('actions/artifacts?name=bandcamp-releases&per_page=100'))
    for artifact in sorted(artifacts['artifacts'], key=lambda a: a['id'], reverse=True):
        run = artifact['workflow_run']
        if (artifact['expired'] or run['head_branch'] != 'main'
                or run['head_repository_id'] != run['repository_id']):
            continue
        details = json.loads(api(f"actions/runs/{run['id']}"))
        if (details['path'] != '.github/workflows/releases.yaml'
                or details['event'] not in ('workflow_dispatch', 'schedule')):
            continue
        archive = api(f"actions/artifacts/{artifact['id']}/zip")
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            previous = json.loads(z.read('report.json'))
        if 'history' in previous or previous.get('verified') == []:
            history = restore(previous)
            if history or 'history' in previous:
                print(f"Restored {len(history)} albums from run {run['id']}")
                break
    else:
        print('::warning::No previous release history available. Starting a new history.')

    prs = {}
    page = 1
    while True:
        pulls = json.loads(api(f'pulls?base=main&state=all&per_page=100&page={page}'))
        for pr in pulls:
            head = pr['head']
            match = re.fullmatch(r'bandcamp/album-(\d+)', head['ref'])
            if match and (head['repo'] or {}).get('full_name') == repo:
                prs.setdefault(match[1], dict(pr=pr['number'],
                    status='merged' if pr['merged_at'] else pr['state']))
        if len(pulls) < 100:
            break
        page += 1
    (folder/'previous.json').write_text(json.dumps(dict(history=history, prs=prs)))


if __name__ == '__main__':
    github_inputs(Path(sys.argv[1]), os.environ['GITHUB_REPOSITORY'])
