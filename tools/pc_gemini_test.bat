@echo off
chcp 65001 >nul
cd /d "%~dp0"
py -3 pc_gemini.py --test
pause
