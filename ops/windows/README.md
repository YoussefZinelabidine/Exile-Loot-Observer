# Running ELO unattended on Windows (P3-R4)

Three Task Scheduler tasks:

| Task | When | What |
| --- | --- | --- |
| ELO crawler | 2 min after you log on | `crawler.cmd` → `python -m backend.crawler.supervise`; runs until stopped |
| ELO nightly | every day 04:00 UTC (or as soon as possible after, if the PC was off) | `nightly.cmd` → `python -m backend.pipeline --league <league> --date today`, then the update monitor (`python -m backend.crawler.monitor`) and a `pg_dump` backup to `ELO_DATA_DIR\backups` (newest 7 kept). The validation evaluation (`python -m backend.validation`) runs first, so the daily file carries the newest thresholds |
| ELO validate | every day 01:10 local (the program only works 01:00–06:00 local) | `validate.cmd` → `python -m backend.crawler.validate --league <league>`: overnight trade-site listings for the Phase 5 evaluation, through the shared limiter, hard nightly caps |

All three run only while you are logged on; Windows stores no password.

## One-time setup

1. Docker Desktop:
   - Settings → General: turn on "Start Docker Desktop when you sign in".
   - Settings → Resources: turn off "Resource Saver".
   - The Postgres container's restart policy is already `unless-stopped`.
2. Power: the PC never sleeps while plugged in (Settings → System → Power).
3. Register both tasks. Run this from the repo root in PowerShell (no admin needed):

```powershell
$repo = [Security.SecurityElement]::Escape((Resolve-Path .).Path); $user = [Security.SecurityElement]::Escape("$env:USERDOMAIN\$env:USERNAME")
foreach ($t in @(@{n="ELO crawler"; f="crawler.xml"}, @{n="ELO nightly"; f="nightly.xml"}, @{n="ELO validate"; f="validate.xml"})) { $xml = (Get-Content "ops\windows\$($t.f)" -Raw).Replace("__REPO__", $repo).Replace("__USER__", $user); Register-ScheduledTask -TaskName $t.n -Xml $xml | Out-Null; "registered $($t.n)" }
```

## Everyday commands

Start the crawler now, without logging off and on again:

```powershell
Start-ScheduledTask -TaskName "ELO crawler"
```

Stop the crawler. Stopping the task alone can leave the Python processes running, so this also ends them: the supervisor first (so it doesn't see its crawler die and plan a restart), then the crawler. Ending the crawler mid-request is safe: the budget and limiter count each request as it is sent. This writes no stop marker.

```powershell
Stop-ScheduledTask -TaskName "ELO crawler"; foreach ($m in 'backend\.crawler\.supervise', 'backend\.crawler\.run') { Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match $m } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force; "stopped $($_.ProcessId)" } }
```

Check whether the crawler is running:

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match 'backend\.crawler' } | Select-Object ProcessId, CreationDate, CommandLine
```

Run the nightly pipeline now:

```powershell
Start-ScheduledTask -TaskName "ELO nightly"
```

See the state and the last result of both tasks:

```powershell
Get-ScheduledTask -TaskName "ELO *" | Get-ScheduledTaskInfo | Select-Object TaskName, LastRunTime, LastTaskResult, NextRunTime
```

Remove both tasks:

```powershell
Unregister-ScheduledTask -TaskName "ELO crawler","ELO nightly" -Confirm:$false
```

## Logs and alerts

- Logs are in `ELO_DATA_DIR\logs`: `crawler-YYYY-MM-DD.log` and `pipeline-YYYY-MM-DD.log` (UTC dates), kept for 30 days.
- Alerts go to the Discord webhook: a crash and each restart, a refusal (the crawler is then **not** restarted), giving up after 6 crashes in 24 h, and a failed nightly run.
- If you ever get "stop marker could not be written", disable the task at once (`Disable-ScheduledTask -TaskName "ELO crawler"`) and free disk space or fix the data folder: without the marker, the next log-on would start the crawler again.

## After a refusal: the stop marker

A refusal (breaker, hard stop, budget, 429, policy mismatch…) or "gave up after repeated crashes" writes `ELO_DATA_DIR\crawler-stopped.txt` with the reason and the time. While that file exists, **every** start refuses: log-on, Windows' own log-on after an update, `Start-ScheduledTask`, or a manual run. Nothing deletes it but you.

1. Read the reason and the crawler log for that day.
2. If the cause is understood and over, delete the marker and start the task:

```powershell
$d = & .\.venv\Scripts\python.exe -c "from backend.common.config import get_settings; print(get_settings().data_dir)"; Get-Content "$d\crawler-stopped.txt"
```

```powershell
$d = & .\.venv\Scripts\python.exe -c "from backend.common.config import get_settings; print(get_settings().data_dir)"; Remove-Item "$d\crawler-stopped.txt"; Start-ScheduledTask -TaskName "ELO crawler"
```

A crawler ended from Task Manager while its supervisor is running exits with code 1 on Windows, so the supervisor treats it as a refusal and writes the marker. That's on the safe side: delete the marker before starting again.

Missing settings (salt, contact info, data folder) are not refusals: the crawler exits with "not configured", is not restarted and writes no marker.

## New league

Change `ELO_LEAGUE` at the top of `nightly.cmd`. The crawler picks the league by itself.
