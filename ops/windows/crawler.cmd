@echo off
rem ELO crawler (P3-R4): runs the supervisor, which restarts the crawler after a crash but never
rem after a refusal. The supervisor writes its own logs to ELO_DATA_DIR\logs\crawler-YYYY-MM-DD.log.
rem Started by the Task Scheduler task "ELO crawler" (see README.md). Working folder = repo root,
rem so the program finds .env.
cd /d "%~dp0..\.."
".venv\Scripts\python.exe" -m backend.crawler.supervise
exit /b %ERRORLEVEL%
