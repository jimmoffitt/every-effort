#!/usr/bin/env bash
# refresh_demo.sh — daily demo-dataset refresh (run on the Pi by
# every-effort-demo-refresh.timer).
#
# Pulls main, syncs the real archive from Strava (run_pipeline.py), rebuilds
# the sanitized data/demo/ set (make_demo_data.py), and — only if the demo
# activities actually changed — commits activities.json plus the four tracked
# example PNGs and pushes, which redeploys every-effort.streamlit.app.
#
# Needs (all gitignored, copied over by hand): .local.env,
# data/strava_tokens.json, data/raw/my_strava_activities.json.
set -euo pipefail

REPO_DIR="${REPO_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}"
cd "$REPO_DIR"
PY=.venv/bin/python

TRACKED_PNGS=(
  data/images/2_sport_stats.png
  data/images/3_bike_stats.png
  data/images/4_annual_stats.png
  data/images/bike_heat_map_all_time.png
)

echo "== $(date -Iseconds) demo refresh start =="

# Start from a clean, current main. Pipeline outputs left over from a
# previous no-change run are discarded so the pull can't conflict.
git checkout -- data/demo "${TRACKED_PNGS[@]}"
git pull --ff-only --quiet origin main

before=$(git rev-parse HEAD:data/demo/activities.json)

"$PY" run_pipeline.py
"$PY" make_demo_data.py > /dev/null

after=$(git hash-object data/demo/activities.json)
if [[ "$before" == "$after" ]]; then
  echo "No new activities — nothing to commit."
  git checkout -- data/demo "${TRACKED_PNGS[@]}"
  exit 0
fi

# Log the newly added activity names, standing in for the manual review step.
"$PY" - <<'PY'
import json, subprocess
old = {a['id'] for a in json.loads(subprocess.check_output(
    ['git', 'show', 'HEAD:data/demo/activities.json']))}
new = json.load(open('data/demo/activities.json'))
added = [a for a in new if a['id'] not in old]
print(f"{len(old)} -> {len(new)} activities; new:")
for a in added:
    print(f"  {a['start_date_local'][:10]}  {a['type']:<10} {a['name']}")
PY

git add data/demo/activities.json data/demo/gear_map.json "${TRACKED_PNGS[@]}"
git commit --quiet -m "Refresh demo dataset and example images (automated, Pi)"
git push --quiet origin main
echo "Pushed $(git rev-parse --short HEAD)."
