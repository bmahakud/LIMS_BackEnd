#!/usr/bin/env bash
# Daily LIMS jobs. Schedule once a day, e.g. with cron (see deploy/README_SCHEDULE.md):
#   15 7 * * *  /path/to/LIMS_BackEnd/deploy/run_daily_jobs.sh >> /path/to/LIMS_BackEnd/logs/daily_jobs.log 2>&1
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${LIMS_PYTHON:-.venv/bin/python}"
echo "=== $(date '+%Y-%m-%d %H:%M:%S') daily jobs"
# Counter-samples whose retention period is ending: alert Storage Custodian / Lab Manager
# (in-app and mobile push). Each sample is alerted once, so running it daily is safe.
"$PY" manage.py notify_disposal_due
