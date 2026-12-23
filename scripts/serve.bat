@echo off
REM Server mode (scripts\server_mode.bat registers this to run at boot): keep the server up, restart it if it stops.
REM No window and no keyboard here, so "timeout" cannot wait: ping is the sleep.
REM While auto_update installs packages it leaves a .hold file: wait for it to go.
cd /d "%~dp0\.."
call "%~dp0_env.bat"
call "%VENV%\Scripts\activate.bat"
:loop
if exist .hold (
  ping -n 6 127.0.0.1 >nul
  goto loop
)
for %%F in (server.log) do if %%~zF GTR 20000000 move /y server.log server.old.log >nul
echo [%date% %time%] starting server>> server.log
uvicorn app.main:app --host 0.0.0.0 --port 8000 >> server.log 2>&1
echo [%date% %time%] server stopped, restarting in 10 s>> server.log
ping -n 11 127.0.0.1 >nul
goto loop
