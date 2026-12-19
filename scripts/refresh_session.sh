#!/usr/bin/env bash
# Refresh quotes.json through the US cash session (9:30–16:05 America/New_York,
# weekdays) and keep a chain alive until the next one.
#
# GitHub's scheduler delivered this repo's America/New_York crons 6–13 hours
# late on Dec 4, 7, and 8 2026, so every run started after the close, took the
# old "one refresh and exit" path, and the cash-session loop never started.
# workflow_dispatch is not delayed. This job therefore waits until the next
# 9:30 ET if it has to, loops until 16:05, and dispatches itself to continue
# before the 6-hour runner limit. The UTC crons are only watchdogs for a chain
# that has died.
#
# Off-hours and weekends the next open is usually farther away than one runner
# can wait. Handing off immediately in that case re-dispatched every couple of
# minutes, published quotes.json on every loop, and flooded Pages deploys
# (Dec 19 2026). When the open is beyond this runner, sleep out the remaining
# budget first, skip the closed-market publish, then hand off.
set -uo pipefail

INTERVAL="${INTERVAL:-420}"          # 7 minutes between refreshes; fetch and push add about a minute
MAX_RUN="${MAX_RUN:-$((330 * 60))}" # 5.5 hours, then hand off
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

# Seconds until the next weekday 9:30 ET. During the session this is tomorrow's open.
seconds_until_open() {
  python3 - <<'PY'
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
ET = ZoneInfo("America/New_York")
now = datetime.now(ET)

def at_open(day):
    return datetime(day.year, day.month, day.day, 9, 30, tzinfo=ET)

if now.weekday() < 5:
    op = at_open(now.date())
    if now < op:
        print(max(0, int((op - now).total_seconds())))
        raise SystemExit
day = now.date() + timedelta(days=1)
while day.weekday() >= 5:
    day += timedelta(days=1)
print(max(0, int((at_open(day) - now).total_seconds())))
PY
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

run_session() {
  local n=0
  while in_session && [ "$n" -lt 50 ] && [ $((SECONDS - start)) -lt "$MAX_RUN" ]; do
    n=$((n + 1))
    echo "refresh $n at $(TZ=America/New_York date)"
    publish || true
    if ! in_session || [ "$n" -ge 50 ] || [ $((SECONDS - start)) -ge "$MAX_RUN" ]; then
      break
    fi
    sleep "$INTERVAL"
  done
  echo "session loop stopped after $n refreshes"
}

git config user.name "quotes-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

start=$SECONDS
for _guard in 1 2 3 4 5 6 7 8; do
  if in_session; then
    run_session
    if in_session; then
      echo "still in session after the runner budget; handing off"
      handoff || exit 1
      exit 0
    fi
    echo "cash session over after this runner"
  fi
  wait_s=$(seconds_until_open)
  rem=$((MAX_RUN - (SECONDS - start)))
  echo "outside the cash session ($(TZ=America/New_York date)); next open in ${wait_s}s, runner budget left ${rem}s"
  if [ "$rem" -le 0 ]; then
    echo "runner budget spent; handing off"
    handoff || exit 1
    exit 0
  fi
  if [ "$rem" -lt 60 ] && [ "$wait_s" -lt "$rem" ]; then
    echo "runner budget nearly spent; handing off"
    handoff || exit 1
    exit 0
  fi
  if [ "$wait_s" -le 2 ]; then
    sleep 2
    continue
  fi
  if [ "$wait_s" -ge $((rem - 30)) ]; then
    sleep_s=$((rem - 30))
    if [ "$sleep_s" -gt 0 ]; then
      echo "next open is beyond this runner; sleeping ${sleep_s}s before handing off"
      sleep "$sleep_s"
    fi
    echo "runner budget spent while waiting for the next open; handing off"
    handoff || exit 1
    exit 0
  fi
  echo "sleeping ${wait_s}s until the cash session"
  sleep "$wait_s"
done
echo "wait loop ended; handing off"
handoff || exit 1
