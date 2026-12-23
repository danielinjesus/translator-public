@echo off
REM Start the server for your network (open http://<this-pc-ip>:8000 from any device),
REM plus the public tunnel once scripts\tunnel.bat has set it up on this PC.
cd /d "%~dp0\.."
call "%~dp0_env.bat"
call "%VENV%\Scripts\activate.bat"
call "%~dp0_tunnel.bat"
uvicorn app.main:app --host 0.0.0.0 --port 8000
