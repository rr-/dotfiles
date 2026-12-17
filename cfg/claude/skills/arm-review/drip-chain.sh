#!/bin/bash
# Usage: drip-chain.sh WAIT_PR BRANCH[:N]... : run inside the repo. After PR
# WAIT_PR merges (- for none), for each branch in turn puts its top N commits
# (default 1) alone on the default branch, runs the repo's checks, opens its PR,
# waits for it to merge and deletes the local branch.
#
# Checks: <repo>/.claude/drip-check.sh WORKTREE when it exists (exit nonzero
# to stop the chain); otherwise prek when the repo has a prek or pre-commit
# config, then `just test` when the justfile has a test recipe.
#
# Merging: auto-merge (rebase) when the repo allows it; otherwise the chain
# waits for the PR's checks to pass and rebase-merges it itself.
set -u
R=$(git rev-parse --show-toplevel) || exit 1
REPO=$(gh repo view --json nameWithOwner --jq .nameWithOwner) || exit 1
W=${XDG_CACHE_HOME:-$HOME/.cache}/drip-chain/${REPO//\//-}
AUTO=$(gh api "repos/$REPO" --jq .allow_auto_merge)
# The branch PRs go into: main, master or whatever the repo uses.
BASE=origin/$(gh api "repos/$REPO" --jq .default_branch) || exit 1
# Tell track about each PR: its forge hook sees only gh commands typed in a
# session, not the ones this script runs. Best effort: track may be missing,
# and a branch pr/<id> may have no ticket <id>.
PROJECT=$(track --here "$R" 2>/dev/null | awk 'NR == 1 {print $1}')
tell_track() {
  command -v track >/dev/null || return 0
  [ -n "$PROJECT" ] && track link "$PROJECT/${1#pr/}" "$2" >/dev/null 2>&1
  track refresh "$2" >/dev/null 2>&1
  return 0
}
wait_pr() {
  [ "$1" = - ] && return
  until [ "$(gh pr view "$1" --repo "$REPO" --json state --jq .state)" = MERGED ]; do sleep 60; done
}
checks() {
  if [ -x "$R/.claude/drip-check.sh" ]; then "$R/.claude/drip-check.sh" "$W"; return; fi
  if [ -e prek.toml ] || [ -e .pre-commit-config.yaml ]; then
    if command -v prek >/dev/null; then p=prek; else p="uv run prek"; fi
    $p run --all-files >/dev/null 2>&1 || { echo "PREK $1"; return 1; }
  fi
  if [ -e justfile ] && just --summary 2>/dev/null | tr ' ' '\n' | grep -qx test; then
    just test >/tmp/drip-test.log 2>&1 || { echo "TEST $1: $(tail -3 /tmp/drip-test.log)"; return 1; }
  fi
}
wait_pr "$1"; shift
cd "$R"
mkdir -p "$(dirname "$W")"
[ -d "$W" ] || git worktree add -q --detach "$W" "$BASE"
for b in "$@"; do
  git fetch -q origin
  # BRANCH:N lands the top N commits of BRANCH as one PR (default 1).
  n=1; case "$b" in *:*) n=${b##*:}; b=${b%:*};; esac
  c=$(git rev-parse "$b")
  cd "$W" && git checkout -q --detach "$BASE" && git cherry-pick "$c~$n..$c" >/dev/null 2>&1 || { git cherry-pick --abort 2>/dev/null; echo "CONFLICT $b"; exit 1; }
  git branch -f "$b" HEAD && git checkout -q "$b"
  checks "$b" || exit 1
  git push -q --force-with-lease -u origin "$b" 2>/dev/null || { echo "PUSH $b"; exit 1; }
  # A prepared title and body ($PR_TEXT_DIR/pr-<branch>.title / .md) win over
  # the tip commit's, so a multi-commit PR opens with its own description.
  pf=${PR_TEXT_DIR:-/tmp}/pr-${b//\//-}
  title=$(git log --format=%s -1)
  body=$(git log --format=%b -1 | python3 -c "import sys; t=sys.stdin.read().strip(); print('\n\n'.join(' '.join(p.split('\n')) for p in t.split('\n\n')))")
  [ -f "$pf.title" ] && title=$(cat "$pf.title")
  [ -f "$pf.md" ] && body=$(cat "$pf.md")
  u=$(gh pr create --assignee @me --head "$b" --title "$title" --body "$body" 2>&1 | grep -o 'https://github.com/[^ ]*/pull/[0-9]*' | head -1)
  [ -n "$u" ] || { echo "PR $b"; exit 1; }
  pr=${u##*/}
  echo "OPENED $b #$pr"
  # Track hears of the PR once it waits on CI or auto-merge, not before: a
  # fetch between gh pr create and gh pr merge --auto stores an open PR with
  # no checks and no auto-merge, the user's move until the next fetch.
  if [ "$AUTO" = true ]; then
    gh pr merge "$pr" --rebase --auto >/dev/null 2>&1
    tell_track "$b" "$u"
  else
    sleep 20
    tell_track "$b" "$u"
    gh pr checks "$pr" --watch --interval 30 >/dev/null 2>&1 || { echo "CI $b #$pr"; exit 1; }
    gh pr merge "$pr" --rebase >/dev/null 2>&1 || { echo "MERGE $b #$pr"; exit 1; }
  fi
  cd "$R"
  wait_pr "$pr"; echo "MERGED $b #$pr"
  tell_track "$b" "$u"
  git -C "$W" checkout -q --detach
  # Branches stacked on the old commit move onto the default branch, so a review
  # range based on $b keeps working once $b is gone. Only stack tips are
  # rebased (in the drip worktree); --update-refs carries the ones below.
  git fetch -q origin
  stacked=$(git for-each-ref --format='%(refname:short)' --contains "$c" refs/heads/ | grep -vx "$b")
  for s in $stacked; do
    tip=1
    for o in $stacked; do
      [ "$o" != "$s" ] && git merge-base --is-ancestor "$s" "$o" && tip=0
    done
    [ $tip = 1 ] || continue
    if git -C "$W" rebase -q --onto "$BASE" "$c" "$s" --update-refs >/dev/null 2>&1; then
      echo "RESTACKED $s"
    else
      git -C "$W" rebase --abort 2>/dev/null
      echo "RESTACK-FAILED $s (conflict, or a worktree holds it)"
    fi
    git -C "$W" checkout -q --detach
  done
  # A merged branch is spent: delete it.
  git branch -D -q "$b"
done
