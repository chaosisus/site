"""Select new link-check findings and open review issues in GitHub Actions."""
import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path


MARKER = re.compile(r'<!-- catalogue-link:([0-9a-f]{20}) -->')
BATCH_SIZE = 15


def gh(*args):
    return subprocess.check_output(['gh', *args], text=True)


def select(findings, branches, bodies):
    already_reported = {ident for body in bodies for ident in MARKER.findall(body or '')}
    replacements, issues = [], []
    for row in findings:
        ident = row['id']
        if f'link-check/{ident}' in branches:
            continue
        if row['replacement']:
            replacements.append({'id': ident, 'slug': row['slug']})
        elif ident not in already_reported:
            issues.append(ident)
    return replacements[:BATCH_SIZE], issues[:BATCH_SIZE], max(0, len(replacements) - BATCH_SIZE), max(0, len(issues) - BATCH_SIZE)


def plan(out, repo):
    endpoint = f'repos/{repo}'
    findings = json.loads((out / 'report.json').read_text())['findings']
    branches, bodies = set(), []
    if findings:
        branches = set(gh('api', '--paginate', f'{endpoint}/pulls?state=all&per_page=100',
                          '--jq', '.[] | .head.ref | select(startswith("link-check/"))').splitlines())
    if any(not row['replacement'] for row in findings):
        bodies = gh('api', '--paginate', f'{endpoint}/issues?state=all&per_page=100',
                    '--jq', '.[] | select(has("pull_request") | not) | .body // empty '
                            '| scan("<!-- catalogue-link:[0-9a-f]{20} -->")').splitlines()
    replacements, issues, queued_prs, queued_issues = select(findings, branches, bodies)
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
        print('replacements=' + json.dumps(replacements, separators=(',', ':')), file=output)
        print('issues=' + json.dumps(issues, separators=(',', ':')), file=output)
    with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a') as summary:
        print(f'\nNew this run: {len(replacements)} PRs and {len(issues)} issues. '
              f'Deferred by the per-run limit: {queued_prs} PRs and {queued_issues} issues.', file=summary)


def open_issues(out, repo, issues, run_url):
    findings = {row['id']: row for row in json.loads((out / 'report.json').read_text())['findings']}
    for ident in issues:
        if not re.fullmatch(r'[0-9a-f]{20}', ident):
            raise ValueError('invalid issue identifier')
        target = out / ident
        slug = findings[ident]['slug']
        if not re.fullmatch(r'[a-z0-9-]+', slug):
            raise ValueError('invalid band slug')
        expected = (target / 'before.sha256').read_text().strip()
        band = Path('data/bands') / f'{slug}.yaml'
        if not band.is_file() or hashlib.sha256(band.read_bytes()).hexdigest() != expected:
            print(f'Profile {slug} changed during the scan. The next scan will check the current version.')
            continue
        body = (target / 'body.md').read_text() + f'\n[Link check run]({run_url})\n'
        (target / 'body.md').write_text(body)
        print(gh('issue', 'create', '--repo', repo, '--title', (target / 'title.txt').read_text().strip(),
                 '--body-file', str(target / 'body.md')).strip())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('--repo', required=True)
    parser.add_argument('--issues', type=json.loads)
    parser.add_argument('--run-url')
    args = parser.parse_args()
    if args.issues is not None:
        open_issues(args.out, args.repo, args.issues, args.run_url)
    else:
        plan(args.out, args.repo)
