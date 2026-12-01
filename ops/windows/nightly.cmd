@echo off
rem ELO nightly pipeline (P3-3, P3-R4): classify -> aggregate -> build -> publish for the current
rem league. Started at 04:00 UTC by the Task Scheduler task "ELO nightly" (see README.md).
rem Output goes to ELO_DATA_DIR\logs\pipeline-YYYY-MM-DD.log (UTC date).
rem Change ELO_LEAGUE when a new league starts.
setlocal
set "ELO_LEAGUE=Covens"
cd /d "%~dp0..\.."

rem ELO_DATA_DIR comes from .env through the program's own settings (not a secret).
for /f "usebackq delims=" %%d in (`.venv\Scripts\python.exe -c "from backend.common.config import get_settings; print(get_settings().data_dir or '')"`) do set "DATA_DIR=%%d"
if "%DATA_DIR%"=="" (
  echo ELO_DATA_DIR is not set in .env
  exit /b 2
)
for /f "usebackq delims=" %%t in (`powershell -NoProfile -Command "[DateTime]::UtcNow.ToString('yyyy-MM-dd')"`) do set "TODAY=%%t"
for /f "usebackq delims=" %%s in (`powershell -NoProfile -Command "[DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')"`) do set "STARTED=%%s"
if not exist "%DATA_DIR%\logs" mkdir "%DATA_DIR%\logs"
set "LOG=%DATA_DIR%\logs\pipeline-%TODAY%.log"

rem Pipeline logs older than 30 days are deleted (same rule as the crawler logs).
forfiles /p "%DATA_DIR%\logs" /m pipeline-*.log /d -30 /c "cmd /c del @path" >nul 2>&1

echo ===== %STARTED% nightly start (%ELO_LEAGUE%) >> "%LOG%"
".venv\Scripts\python.exe" -m backend.pipeline --league "%ELO_LEAGUE%" --date today >> "%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
echo ===== nightly end, exit %RC% >> "%LOG%"
exit /b %RC%
