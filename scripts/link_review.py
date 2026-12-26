"""Plan link replacement PRs and reconcile ongoing review issues."""
import argparse
import base64
import hashlib
import html
import json
import os
import re
import subprocess
import zlib
from collections import defaultdict
from pathlib import Path


PR_LIMIT = 15
ISSUE_LIMIT = 60_000
ISSUE_TITLES = {'photo': 'Profile photos', 'youtube': 'YouTube'}
SITE = 'https://chaosis.us/'
START = '<!-- catalogue-link-review:start -->'
END = '<!-- catalogue-link-review:end -->'
STATE = re.compile(r'<!-- catalogue-link-review:state:([A-Za-z0-9+/=]+) -->')
CHECKED = re.compile(r'^- \[[xX]\].*<!-- catalogue-link:([0-9a-f]{20}) -->$', re.MULTILINE)


def gh(*args):
    return subprocess.check_output(['gh', *args], text=True)


def select_proposals(findings, removals, branches):
    candidates = [row for row in findings if row['replacement']] + removals
    proposals = [{'id': row['id'], 'slug': row['slug']} for row in candidates
                 if f'link-check/{row["id"]}' not in branches]
    return proposals[:PR_LIMIT], max(0, len(proposals) - PR_LIMIT)


def plan(out, repo):
    report = json.loads((out / 'report.json').read_text())
    findings, removals = report['findings'], report['removals']
    branches = set()
    if removals or any(row['replacement'] for row in findings):
        branches = set(gh('api', '--paginate', f'repos/{repo}/pulls?state=all&per_page=100',
                          '--jq', '.[] | .head.ref | select(startswith("link-check/"))').splitlines())
    proposals, queued = select_proposals(findings, removals, branches)
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
        print('proposals=' + json.dumps(proposals, separators=(',', ':')), file=output)
    with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a') as summary:
        print(f'\nNew catalogue PRs: {len(proposals)}. Deferred: {queued}.', file=summary)


def issue_state(body):
    encoded = STATE.search(body)
    if not encoded:
        return None
    data = json.loads(zlib.decompress(base64.b64decode(encoded[1])))
    return (data['category'], data['error']), set(data['ids'])


def report_groups(report, previous):
    groups = defaultdict(dict)
    for row in report['findings'] + report['unverified_links']:
        if row['section'] != 'live' and row['detail'] != 'HTTP 429':
            category = 'photo' if row['section'] == 'photo' else 'youtube'
            groups[category, row['detail']][row['id']] = row
    throttled = {row['id']: row for row in report['throttled'] if row['section'] != 'live'}
    for group, (_, old_ids) in previous.items():
        for ident in old_ids & throttled.keys():
            groups[group][ident] = dict(throttled[ident], waiting=True)
    return groups


def list_issues(repo):
    raw = gh('api', '--paginate', '--slurp', f'repos/{repo}/issues?state=all&per_page=100')
    issues = {}
    for page in json.loads(raw):
        for issue in page:
            if 'pull_request' in issue or (issue.get('user') or {}).get('login') != 'github-actions[bot]':
                continue
            body = issue.get('body') or ''
            state = issue_state(body) if START in body and END in body else None
            if state:
                group, ids = state
                if group in issues:
                    raise ValueError(f'Multiple managed issues for {group}')
                issues[group] = issue, ids
    return issues


def checklist(rows, checked):
    for ident, row in sorted(rows.items(), key=lambda entry: (entry[1]['slug'], entry[1]['title'], entry[0])):
        slug = row['slug']
        title = '' if row['section'] == 'photo' else ' · ' + html.escape(row['title'])
        note = ' · Replacement candidate found' if row.get('replacement') else ''
        if row.get('context'):
            note += ' · ' + html.escape(row['context'])
        if row.get('waiting'):
            note = ' · Awaiting recheck'
        check = 'x' if ident in checked else ' '
        url = html.escape(row['url'])
        yield f'- [{check}] [{slug}]({SITE}bands/{slug}/){title} · <{url}>{note} <!-- catalogue-link:{ident} -->'


def updated_body(group, rows, run_url, existing=''):
    category, error = group
    state = json.dumps(dict(category=category, error=error, ids=sorted(rows)), separators=(',', ':'))
    encoded = base64.b64encode(zlib.compress(state.encode())).decode()
    before = after = ''
    if START in existing and END in existing:
        before, _, managed = existing.partition(START)
        _, _, after = managed.partition(END)
    header = (f'{before}{START}\n<!-- catalogue-link-review:state:{encoded} -->\n'
              f'**{len(rows)} outstanding** · {html.escape(error)}\n\n')
    footer = f'\n[Link checker run and full report]({run_url})\n{END}{after}'
    limit = ISSUE_LIMIT - len((header + footer).encode()) - 100
    lines, size = [], 0
    for line in checklist(rows, set(CHECKED.findall(existing))):
        size += len(line.encode()) + 1
        if size > limit:
            lines.append('\nAdditional entries are available in the run artifact.')
            break
        lines.append(line)
    issue_body = header + '\n'.join(lines) + '\n' + footer
    if len(issue_body.encode()) > ISSUE_LIMIT:
        raise ValueError('Managed issue body exceeds the allowed size')
    return issue_body


def reconcile(out, repo, run_url, catalogue=Path('data/bands')):
    report = json.loads((out / 'report.json').read_text())
    if not report['full_scan']:
        print('Ongoing review issues are updated by full catalogue scans.')
        return
    snapshot = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in catalogue.glob('*.yaml')}
    if snapshot != report['catalogue']:
        print('The catalogue changed during the scan. The next full scan will update the review issues.')
        return

    previous = list_issues(repo)
    groups = report_groups(report, previous)
    for group in sorted(groups.keys() | previous.keys()):
        rows = groups.get(group, {})
        issue, old_ids = previous.get(group, (None, set()))
        if not rows and (not issue or issue['state'] == 'closed'):
            continue

        existing = (issue.get('body') or '') if issue else ''
        if not issue or rows.keys() != old_ids:
            body = out / 'issue-update.md'
            body.write_text(updated_body(group, rows, run_url, existing))
            if issue:
                print(gh('issue', 'edit', str(issue['number']), '--repo', repo, '--body-file', str(body)).strip())
            else:
                category, error = group
                title = f'{ISSUE_TITLES[category]} · {error}'[:140]
                print(gh('issue', 'create', '--repo', repo, '--title', title, '--body-file', str(body)).strip())

        if issue and not rows:
            print(gh('issue', 'close', str(issue['number']), '--repo', repo, '--reason', 'completed').strip())
        elif issue and issue['state'] == 'closed':
            print(gh('issue', 'reopen', str(issue['number']), '--repo', repo).strip())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('--repo', required=True)
    parser.add_argument('--run-url', help='reconcile ongoing issues for this full run')
    args = parser.parse_args()
    if args.run_url:
        reconcile(args.out, args.repo, args.run_url)
    else:
        plan(args.out, args.repo)
