@echo off
REM New home desktop, everything in one go: install, sign in, fill .env, connect the public address, check,
REM then server mode (no sleep, starts at boot, deploys new code from GitHub by itself). Each sign-in shows a
REM code or a link: approve it in a browser on ANY device where you are already signed in (your laptop or phone),
REM so no password is typed here.
cd /d "%~dp0\.."
call "%~dp0setup.bat" || (pause & exit /b 1)
call "%~dp0_env.bat"
call "%VENV%\Scripts\activate.bat"
echo.
echo === 1/6 GitHub: read-only key for automatic updates, then forget the GitHub sign-in on this PC ===
python -m scripts.deploy_key --forget-github-login || (pause & exit /b 1)
echo.
echo === 2/6 Azure sign-in ===
az account show >nul 2>nul || az login --use-device-code || (pause & exit /b 1)
echo.
echo === 3/6 .env from Azure, with a sign-in for this PC alone ===
python -m scripts.make_env --service-principal || (pause & exit /b 1)
echo Signing your own Azure account out of this PC (the server uses its own sign-in from now on)
az logout
echo.
echo === 4/6 Public address (Cloudflare: pick cloudaimarket.com, then Authorize) ===
python -m scripts.tunnel || (pause & exit /b 1)
echo.
echo === 5/6 Check (a new sign-in can take a minute to work: if Foundry fails, run scripts\selfcheck.bat again) ===
python -m scripts.selfcheck
echo.
echo === 6/6 Server mode: no sleep, start at boot, updates from GitHub (Windows asks for administrator rights) ===
call "%~dp0server_mode.bat" || (pause & exit /b 1)
echo.
python -m scripts.tunnel --status
echo.
echo Done. The server runs in the background, comes back after every restart,
echo and picks up new code from GitHub within 5 minutes of a push (log: update.log).
pause
