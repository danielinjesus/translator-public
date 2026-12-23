@echo off
REM One-time setup on Windows (double-click or run from any folder).
cd /d "%~dp0\.."
call "%~dp0_env.bat"
REM "python" alone can be the Microsoft Store stub on a fresh Windows, so ask for a version instead of using "where".
py -3.12 --version >nul 2>nul || python --version >nul 2>nul || (
  echo Installing Python 3.12...
  winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements
)
py -3.12 --version >nul 2>nul || python --version >nul 2>nul || (
  echo [!] Python was just installed: close this window, open a NEW one and run this again
  exit /b 1
)
where az >nul 2>nul || (
  echo Installing Azure CLI...
  winget install --id Microsoft.AzureCLI -e --accept-source-agreements --accept-package-agreements
)
where ffmpeg >nul 2>nul || (
  echo Installing ffmpeg...
  winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements
)
where ffmpeg >nul 2>nul || echo [!] ffmpeg still not found: open a NEW terminal window, or set FFMPEG_PATH in .env
where cloudflared >nul 2>nul || (
  echo Installing cloudflared ^(for the public address^)...
  winget install --id Cloudflare.cloudflared -e --accept-source-agreements --accept-package-agreements
)
if not exist "%VENV%\Scripts\python.exe" (py -3.12 -m venv "%VENV%" || python -m venv "%VENV%")
if not exist "%VENV%\Scripts\python.exe" (
  echo [!] Could not create the Python environment in %VENV%
  exit /b 1
)
call "%VENV%\Scripts\activate.bat"
python -m pip install --upgrade pip
REM -dev adds pytest: the automatic updates run the tests before they switch to new code
pip install -r requirements-dev.txt || exit /b 1
if not exist .env copy .env.example .env
echo.
echo Python environment: %VENV%
echo Done. Next: az login, scripts\make_env.bat (fills .env from Azure),
echo       then scripts\selfcheck.bat and scripts\run.bat
echo       (or scripts\first_run.bat, which does all of that)
