@echo off
rem Build a clean source-only ZIP using 7z.exe (store mode).
rem Excluded: .venv / __pycache__ / data / .git / *.db / *.pyc / *.zip
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0package.ps1"
if errorlevel 1 (
  echo PACKAGE FAILED
  pause
  exit /b 1
)
