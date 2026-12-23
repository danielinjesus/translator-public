@echo off
REM Used by run.bat and update.bat: once scripts\tunnel.bat has set up this PC, open the public address too.
set "TUNNEL_CONFIG=%USERPROFILE%\.cloudflared\translator.yml"
if not exist "%TUNNEL_CONFIG%" exit /b 0
tasklist /fi "imagename eq cloudflared.exe" | find /i "cloudflared.exe" >nul && (
  echo Tunnel already running.
  exit /b 0
)
echo Starting tunnel: https://translator.cloudaimarket.com
start "translator tunnel" /min cloudflared --config "%TUNNEL_CONFIG%" tunnel run
exit /b 0
