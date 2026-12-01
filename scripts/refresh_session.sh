#!/usr/bin/env bash
# Refresh quotes.json through the US cash session (9:30–16:05 America/New_York, weekdays).
#
# GitHub does not honor this repo's */5 schedule: the last 100 runs were all at
# least 50 minutes apart (median about 63). A job therefore loops here, about
# every 8 minutes, instead of waiting for cron. It stops at 5.5 hours (under the
# 6-hour runner limit) and dispatches the same workflow to continue, unless
# another run is already waiting. Outside the session it refreshes once.
set -uo pipefail

INTERVAL=420          # 7 minutes between refreshes; fetch and push add about a minute
MAX_RUN=$((330 * 60)) # 5.5 hours, then hand off
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

hm() { TZ=America/New_York date +%H%M; }
dow() { TZ=America/New_York date +%u; }

in_session() {
  local day now
  day=$(dow)
  now=$((10#$(hm)))
  [ "$day" -le 5 ] && [ "$now" -ge 930 ] && [ "$now" -lt 1605 ]
}

publish() {
  python3 scripts/fetch_quotes.py || echo "fetch failed; publishing whatever quotes.json holds" >&2
  cp quotes.json /tmp/quotes.json
  local i
  for i in 1 2 3 4 5 6; do
    git fetch --depth=1 origin main
    git checkout -f -B main origin/main
    cp /tmp/quotes.json quotes.json
    git add quotes.json
    if git diff --cached --quiet; then
      echo "quotes.json unchanged"
      return 0
    fi
    git commit -m "Update quotes"
    if git push origin HEAD:main; then
      return 0
    fi
    echo "push rejected, retry $i" >&2
    sleep $((i * 2))
  done
  echo "could not publish quotes.json" >&2
  return 1
}

handoff() {
  if [ -z "${GH_TOKEN:-}${GITHUB_TOKEN:-}" ]; then
    echo "no token; not dispatching a continuation" >&2
    return 0
  fi
  export GH_TOKEN="${GH_TOKEN:-$GITHUB_TOKEN}"
  local open
  open=$(gh run list --workflow quotes.yml --limit 30 --json status \
    --jq '[.[] | select(.status=="queued" or .status=="pending" or .status=="waiting" or .status=="requested" or .status=="in_progress")] | length')
  echo "open quotes runs (including this one): $open"
  if [ "${open:-0}" -gt 1 ]; then
    echo "another quotes run is already queued; not dispatching"
    return 0
  fi
  gh api --method POST "repos/${GITHUB_REPOSITORY}/actions/workflows/quotes.yml/dispatches" -f ref=main \
    || { echo "dispatch failed" >&2; return 1; }
  echo "dispatched a continuation"
}

git config user.name "quotes-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

if ! in_session; then
  echo "outside the cash session ($(TZ=America/New_York date)); one refresh"
  publish || true
  exit 0
fi

start=$SECONDS
n=0
while in_session && [ "$n" -lt 50 ] && [ $((SECONDS - start)) -lt "$MAX_RUN" ]; do
  n=$((n + 1))
  echo "refresh $n at $(TZ=America/New_York date)"
  publish || true
  if ! in_session || [ "$n" -ge 50 ] || [ $((SECONDS - start)) -ge "$MAX_RUN" ]; then
    break
  fi
  sleep "$INTERVAL"
done

if in_session; then
  echo "still in session after $n refreshes; handing off"
  handoff || exit 1
else
  echo "cash session over after $n refreshes"
fi
