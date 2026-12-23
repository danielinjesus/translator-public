@echo off
REM Update by hand. In server mode this is not needed: the update task checks GitHub every 5 minutes
REM (scripts\auto_update.bat); running this there just does that check now.
REM Otherwise: pull, refresh dependencies (yt-dlp changes often) and start the server in this window.
REM Everything runs inside one ( ) block: cmd.exe parses it before "git pull" can rewrite this file.
cd /d "%~dp0\.."
call "%~dp0_env.bat"
(
  schtasks /query /tn "Live Translator Server" >nul 2>nul && (
    call "%~dp0auto_update.bat"
    pause
    exit /b
  )
  git pull
  call "%VENV%\Scripts\activate.bat"
  pip install -U -r requirements.txt
  pip install -U yt-dlp
  call "%~dp0_tunnel.bat"
  uvicorn app.main:app --host 0.0.0.0 --port 8000
  exit /b
)
