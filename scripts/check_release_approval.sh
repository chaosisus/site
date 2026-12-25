#!/usr/bin/env bash
set -euo pipefail

repo="repos/$GITHUB_REPOSITORY"
pull="$repo/pulls/$PR"
gh api "$repo/collaborators/$REVIEWER/permission" | jq -e '.permission == "admin"'
gh api "$pull" | jq -e --arg sha "$HEAD_SHA" --arg repo "$GITHUB_REPOSITORY" '
  .state == "open" and .draft == false and .base.ref == "main" and
  .user.login == "github-actions[bot]" and .head.repo.full_name == $repo and
  (.head.ref | test("^bandcamp/album-[0-9]+$")) and .head.sha == $sha and .commits == 1'
gh api --paginate --slurp "$pull/reviews" | jq -e \
  --arg reviewer "$REVIEWER" --arg sha "$HEAD_SHA" --arg id "$REVIEW_ID" '
  [ .[][] | select(.user.login == $reviewer and .state != "COMMENTED") ] | last |
  .state == "APPROVED" and .commit_id == $sha and (.id | tostring) == $id'

# Only the generated band record may enter the privileged build.
file=$(git diff --name-only "HEAD...$HEAD_SHA")
[[ "$file" =~ ^data/bands/[a-z0-9-]+\.yaml$ ]]
[[ $(git ls-tree "$HEAD_SHA" -- "$file") == "100644 blob "* ]]
identity="chaos admin <hey@chaosis.us>"
[[ $(git show -s --format='%an <%ae> %cn <%ce>' "$HEAD_SHA") == "$identity $identity" ]]
