@echo off
REM One time per PC: connect it to https://translator.cloudaimarket.com (Cloudflare Tunnel). Extra option: --status
cd /d "%~dp0\.."
call "%~dp0_env.bat"
where cloudflared >nul 2>nul || (
  echo Installing cloudflared...
  winget install --id Cloudflare.cloudflared -e --accept-source-agreements --accept-package-agreements
)
call "%VENV%\Scripts\activate.bat"
python -m scripts.tunnel %*
pause
