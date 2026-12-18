# Daily scheduled jobs

`deploy/run_daily_jobs.sh` runs the jobs that must happen once a day:

| Job | What it does |
|---|---|
| `notify_disposal_due` | Finds counter-samples in storage (status STORED) whose retention period ends within the notice window and alerts the Storage Custodian and Lab Manager, in the web bell and as a mobile push. Each sample is alerted once. |

Settings (optional): `LIMS_SAMPLE_RETENTION_DAYS` (default 180), `LIMS_DISPOSAL_NOTICE_DAYS` (default 7).

## Linux server (cron)

```bash
mkdir -p /path/to/LIMS_BackEnd/logs
crontab -e
# add:
15 7 * * * /path/to/LIMS_BackEnd/deploy/run_daily_jobs.sh >> /path/to/LIMS_BackEnd/logs/daily_jobs.log 2>&1
```

## Windows server (Task Scheduler)

Create a daily task that runs, in the `LIMS_BackEnd` folder:
`.venv\Scripts\python.exe manage.py notify_disposal_due`

## Check it by hand

```bash
.venv/bin/python manage.py notify_disposal_due --dry-run   # lists, sends nothing
deploy/run_daily_jobs.sh                                    # real run
```

## Equipment timer alerts (oven, furnace, mixer)

Timer alerts are already sent whenever someone has the LIMS open on the web or the phone (checked every 20 s).
So that an alert also goes out when nobody has it open, run this every minute on the server:

```bash
# crontab -e
* * * * * cd /path/to/LIMS_BackEnd && .venv/bin/python manage.py check_equipment_timers >> logs/timers.log 2>&1
```

Windows: a Task Scheduler task repeating every 1 minute that runs
`.venv\Scripts\python.exe manage.py check_equipment_timers` in the `LIMS_BackEnd` folder.
An alert is never sent twice.
