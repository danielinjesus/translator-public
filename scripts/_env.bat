@echo off
REM Shared settings for the other scripts (they run: call "%~dp0_env.bat").
REM A Python virtual environment has thousands of files: keep it out of OneDrive-synced folders.
set "VENV=%~dp0..\.venv"
echo "%~dp0" | find /i "OneDrive" >nul && (
  set "VENV=%LOCALAPPDATA%\live-translator\.venv"
  set "PYTHONDONTWRITEBYTECODE=1"
)
REM winget puts ffmpeg here; a window's PATH is not refreshed right after installing it.
set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"
REM Same for the rest of what setup.bat installs with winget: Python, Azure CLI, cloudflared.
set "PATH=%PATH%;%LOCALAPPDATA%\Programs\Python\Launcher;%LOCALAPPDATA%\Programs\Python\Python312"
set "PATH=%PATH%;%ProgramFiles%\Microsoft SDKs\Azure\CLI2\wbin;%ProgramFiles(x86)%\Microsoft SDKs\Azure\CLI2\wbin"
set "PATH=%PATH%;%ProgramFiles(x86)%\cloudflared;%ProgramFiles%\cloudflared"
