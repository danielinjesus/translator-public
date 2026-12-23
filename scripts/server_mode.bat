@echo off
REM Home desktop as a 24/7 server: no sleep, server + tunnel start at boot. Options: -Status -Remove -DryRun
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0server_mode.ps1" %*
