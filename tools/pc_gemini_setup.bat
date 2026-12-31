@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === 1. Python check ===
where py >nul 2>nul
if errorlevel 1 (
  echo Python not found. Installing with winget...
  winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
  echo Python installed. Close this window and run this file again.
  pause
  exit /b
)
echo === 2. Install packages ===
py -3 -m pip install --upgrade playwright requests pillow
echo === 3. Hourly task 06:30-22:30 ===
schtasks /create /f /tn "ThreadsGeminiPC" /sc daily /st 06:30 /ri 60 /du 16:00 /tr "cmd /c cd /d \"%~dp0.\" && py -3 pc_gemini.py >> pc_gemini_run.txt 2>&1"
echo === 4. Google login window ===
py -3 pc_gemini.py --login
echo.
echo Done. Log in to Google in the new Chrome window, then run: py -3 pc_gemini.py --test
pause
