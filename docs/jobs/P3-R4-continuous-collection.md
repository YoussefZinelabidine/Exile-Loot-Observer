# P3-R4 — Continuous collection (24/7 crawler + nightly pipeline)

Goal: the crawler runs all the time on the owner's PC and the pipeline publishes every night at 04:00 UTC (P3-3), with no one watching. The crawler safety rules (CLAUDE.md rule 8) are unchanged; this job only decides how the processes are started, restarted and logged.

## Today

- `python -m backend.crawler.run` is one long process: a ladder pull every 3 h, character fetching in between (≤ 1,700 a day, about one every 50 s).
- Exit 1 = stopped by a refusal (breaker, hard stop, budget, 429, …): **never restart automatically** (module docstring).
- Database errors are not caught (fail closed). But an uncaught Python exception **also exits 1**, so today a crash (e.g. Docker Desktop stopped) can't be told apart from a refusal.
- The pipeline has its own exit codes and alerts; the Task Scheduler XML for it is in `backend/pipeline.py`.
- Alerts go to the Discord webhook (`backend/common/alerts.py`). The Postgres container restart policy is already `unless-stopped`.
- Logs go to the console only.

## A. Crawler agent — code (`backend/crawler/`)

1. **Crash exit code.** `main` catches anything that isn't a refusal or Ctrl+C, logs it (type and message, no request URLs), sends an error alert "crawler crashed: <type>", and returns **3**. Refusals stay 1, `max_*` and Ctrl+C stay 0. Docstring updated.
2. **Supervisor**, `python -m backend.crawler.supervise`, which runs the crawler as a child process:
   - exit 0: stop (nothing to do; log it).
   - exit 1: stop, alert "crawler stopped by a refusal; not restarted".
   - exit 3 or any other code (crash, killed): alert, wait, restart. Wait 5 min, then 10, 20, 40, capped at 60 min. The wait resets after 6 h of clean running. After 6 crashes within 24 h, stop and alert "crawler gave up after repeated crashes".
   - Only one supervisor at a time (a lock file in `ELO_DATA_DIR`); a second one exits at once with a message.
   - Ctrl+C stops the child cleanly, then the supervisor.
3. **Logs to a file**: the supervisor writes the child's output to `ELO_DATA_DIR/logs/crawler-YYYY-MM-DD.log` (UTC day, new file at midnight) and deletes crawler logs older than 30 days. The same logging rules apply as today (no URLs or webhook).
4. Tests: every exit-code path, backoff and reset, give-up after 6, lock file, log rotation and cleanup (fake child process and clock; no network, no real sleep).

## B. Orchestrator — run files (`ops/windows/`, new)

- `crawler.cmd`: `cd` to the repo (so `.env` is found), then `.venv\Scripts\python.exe -m backend.crawler.supervise`.
- `nightly.cmd` and `nightly.xml`: the pipeline task from the `backend/pipeline.py` docstring, with output to `ELO_DATA_DIR/logs/pipeline-YYYY-MM-DD.log`.
- `crawler.xml`: Task Scheduler task "ELO crawler", trigger at log-on, no Task Scheduler restart (the supervisor does that), no time limit.
- `README.md`: the owner's register / unregister / stop commands.

## C. Owner setup (once)

1. Docker Desktop: turn on Settings → General → "Start Docker Desktop when you sign in", and turn off Settings → Resources → "Resource Saver". Resource Saver pauses the engine when it sees no activity and is the likely cause of the earlier stop.
2. Power: the PC never sleeps while plugged in. Windows Update active hours cover the times you're away.
3. Register both tasks with the commands in `ops/windows/README.md`.

## Then (orchestrator, with owner OK)

Start the crawler task and watch the first full cycle: the ladder pull, about 1,700 characters, the daily budget resetting at UTC midnight. The first nightly publish follows at 04:00 UTC. The crawl from 30 Nov already used 200 of that day's budget, which doesn't affect the next days.

## Rules

Crawler agent: only `backend/crawler/`; no network, never read `.env`, never touch the dev DB, no git writes, Postgres tests with `ELO_TEST_DB_SUFFIX=p3r4c`; `ruff format` only on the files you changed; anything unclear: stop and ask.

## Done when

The full backend suite passes, ruff is clean, a fresh Opus review passes, and the owner has registered the tasks.
