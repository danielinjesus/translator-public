@echo off
REM Fill .env from Azure on a new PC. Run `az login` first. Extra options: --keyless, --check
cd /d "%~dp0\.."
call "%~dp0_env.bat"
call "%VENV%\Scripts\activate.bat"
python -m scripts.make_env %*
pause
