@echo off
REM Server mode runs this every 5 minutes: new code on GitHub -> tests -> restart (or roll back). Log: update.log
cd /d "%~dp0\.."
call "%~dp0_env.bat"
call "%VENV%\Scripts\activate.bat"
python -m scripts.auto_update %*
if "%~1"=="" python -m scripts.budget_guard
REM ^ at most once an hour: this billing month's Azure cost vs BUDGET_STOP_KRW (scripts\budget_guard.py).
REM Only append below: cmd.exe keeps reading this file by position while auto_update rewrites it.
if "%~1"=="" python -m scripts.metrics
REM ^ one sample of CPU, memory, users, uptime; a row per hour in logs\metrics.csv (graph: /api/metrics).
