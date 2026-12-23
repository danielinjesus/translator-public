@echo off
cd /d "%~dp0\.."
call "%~dp0_env.bat"
call "%VENV%\Scripts\activate.bat"
python -m scripts.selfcheck %*
pause
