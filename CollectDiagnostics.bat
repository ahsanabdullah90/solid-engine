@echo off
title Solid Engine diagnostics
if not exist "%~dp0backend\.venv\Scripts\python.exe" (
  echo The app has not been set up here yet. Start SolidEngine.bat once first.
) else (
  "%~dp0backend\.venv\Scripts\python.exe" "%~dp0backend\scripts\diagnostics.py"
)
pause
