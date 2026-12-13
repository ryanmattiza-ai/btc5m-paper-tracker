#!/usr/bin/env bash
# GitHub Actions job body: restore DB from the committed SQL dump, run tracker.py, commit data every ~5 min,
# chain the next run shortly before RUN_UNTIL, final commit. PAPER ONLY.
set -u
cd "$GITHUB_WORKSPACE"
git config user.name "github-actions[bot]"
git config user.email "41898283+github-actions[bot]@users.noreply.github.com"
mkdir -p work data logs
export BTC5M_DB="$PWD/work/btc5m_us.sqlite" BTC5M_CSV="$PWD/data/markets_us.csv"
python3 gh/restore.py data/btc5m_us.sql "$BTC5M_DB" || exit 1
START=$(date +%s); export RUN_UNTIL=$((START + RUN_SECS))
echo "run ${GITHUB_RUN_ID} start $(date) run_until $(date -d @$RUN_UNTIL)"
: > work/tracker.log
tail -n +1 -F work/tracker.log 2>/dev/null &
TAILPID=$!

sync_data() {
  python3 gh/dump.py "$BTC5M_DB" data/btc5m_us.sql || return 1
  tail -n 400 work/tracker.log > logs/tracker_latest.log
  echo "run ${GITHUB_RUN_ID} attempt ${GITHUB_RUN_ATTEMPT} last_sync $(date -u +%FT%TZ) run_until $(date -u -d @$RUN_UNTIL +%FT%TZ)" > logs/runner_status.txt
  git add data/btc5m_us.sql data/markets_us.csv logs/tracker_latest.log logs/runner_status.txt
  git diff --cached --quiet || git commit -q -m "data: $1 $(date -u +%FT%TZ) [run ${GITHUB_RUN_ID}]"
  for i in 1 2 3 4 5 6; do
    git push -q origin HEAD:main && return 0
    # someone else (a code push) moved main: take their tree, put our data files back on top, recommit. (The old
    # 'git pull --rebase' failed on the dirty working tree, because tracker.py rewrites data/markets_us.csv continuously.)
    if git fetch -q origin main; then
      mkdir -p work/keep; cp data/btc5m_us.sql data/markets_us.csv work/keep/ 2>/dev/null; cp logs/tracker_latest.log logs/runner_status.txt work/keep/ 2>/dev/null
      git reset -q --hard origin/main
      cp work/keep/btc5m_us.sql work/keep/markets_us.csv data/ 2>/dev/null; cp work/keep/tracker_latest.log work/keep/runner_status.txt logs/ 2>/dev/null
      git add data/btc5m_us.sql data/markets_us.csv logs/tracker_latest.log logs/runner_status.txt
      git diff --cached --quiet || git commit -q -m "data: $1 $(date -u +%FT%TZ) [run ${GITHUB_RUN_ID}] (re-based on new main)"
    fi
    sleep $((i * 3))
  done
  echo "push failed after retries"; return 1
}

start_tracker() { python3 -u tracker.py >> work/tracker.log 2>&1 & TP=$!; echo "tracker pid $TP"; }
start_tracker
last_sync=$(date +%s); dispatched=0
while true; do
  sleep 5
  now=$(date +%s)
  if [ $dispatched = 0 ] && [ $now -ge $((RUN_UNTIL - 150)) ]; then
    gh workflow run tracker.yml -R "$GITHUB_REPOSITORY" --ref main -f reason="chain from ${GITHUB_RUN_ID}" && dispatched=1 && echo "dispatched next run"
  fi
  if ! kill -0 $TP 2>/dev/null; then
    wait $TP; code=$?
    if [ $now -ge $RUN_UNTIL ]; then echo "tracker handoff exit code=$code"; break; fi
    echo "tracker exited early code=$code, restarting in 3s"; sleep 3; start_tracker
  fi
  if [ $((now - last_sync)) -ge 300 ]; then sync_data periodic; last_sync=$now; fi
done
sync_data final
if [ $dispatched = 0 ]; then gh workflow run tracker.yml -R "$GITHUB_REPOSITORY" --ref main -f reason="chain-final from ${GITHUB_RUN_ID}"; fi
kill $TAILPID 2>/dev/null; exit 0
