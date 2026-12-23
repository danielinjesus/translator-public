@echo off
REM Server mode: keep the public address up. cloudflared reconnects by itself; this restarts it if it exits.
cd /d "%~dp0\.."
call "%~dp0_env.bat"
set "TUNNEL_CONFIG=%USERPROFILE%\.cloudflared\translator.yml"
:loop
for %%F in (tunnel.log) do if %%~zF GTR 20000000 move /y tunnel.log tunnel.old.log >nul
if exist "%TUNNEL_CONFIG%" (
  echo [%date% %time%] starting tunnel>> tunnel.log
  cloudflared --config "%TUNNEL_CONFIG%" tunnel run >> tunnel.log 2>&1
)
ping -n 31 127.0.0.1 >nul
goto loop
