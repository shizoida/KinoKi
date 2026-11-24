@echo off
cd /d "%~dp0"

tasklist /FI "IMAGENAME eq KinoKi.exe" 2>nul | find /I "KinoKi.exe" >nul
if %errorlevel%==0 (
  echo.
  echo KinoKi.exe is still running. Close the app, then run build_exe.bat again.
  pause
  exit /b 1
)

python -m PyInstaller --noconfirm --clean --onefile --windowed --name KinoKi --paths . --hidden-import vlc kinoki_entry.py
echo.
echo Executable: dist\KinoKi.exe
pause
