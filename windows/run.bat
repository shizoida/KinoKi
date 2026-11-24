@echo off
cd /d "%~dp0"
python -m kinoki.main
if errorlevel 1 (
  echo.
  echo KinoKi failed to start. See the error above.
  pause
)
