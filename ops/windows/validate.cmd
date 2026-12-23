@echo off
rem ELO validation listings (P5-C1): overnight trade searches for the Phase 5 evaluation.
rem Started at 01:10 local by the Task Scheduler task "ELO validate" (see README.md). The program
rem itself refuses outside 01:00-06:00 local and stops at 06:00. Output goes to
rem ELO_DATA_DIR\logs\validate-YYYY-MM-DD.log (local date). Change ELO_LEAGUE when a new league starts.
setlocal
set "ELO_LEAGUE=Covens"
rem First nights: a smoke-sized run until the trade policy names and limits are confirmed live
rem (P5-1). Clear the value to use the full hard-coded nightly caps.
set "ELO_VALIDATE_LIMITS=--max-searches 2 --max-fetches 4"
cd /d "%~dp0..\.."
for /f "usebackq delims=" %%d in (`.venv\Scripts\python.exe -c "from backend.common.config import get_settings; print(get_settings().data_dir or '')"`) do set "DATA_DIR=%%d"
if "%DATA_DIR%"=="" (
  echo ELO_DATA_DIR is not set in .env
  exit /b 2
)
for /f "usebackq delims=" %%t in (`powershell -NoProfile -Command "(Get-Date).ToString('yyyy-MM-dd')"`) do set "TODAY=%%t"
if not exist "%DATA_DIR%\logs" mkdir "%DATA_DIR%\logs"
set "LOG=%DATA_DIR%\logs\validate-%TODAY%.log"
forfiles /p "%DATA_DIR%\logs" /m validate-*.log /d -30 /c "cmd /c del @path" >nul 2>&1
echo ===== validate start (%ELO_LEAGUE%) >> "%LOG%"
".venv\Scripts\python.exe" -m backend.crawler.validate --league "%ELO_LEAGUE%" %ELO_VALIDATE_LIMITS% >> "%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
echo ===== validate end, exit %RC% >> "%LOG%"
exit /b %RC%
