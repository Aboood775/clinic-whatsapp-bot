@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Starting clinic bot server...
echo Dashboard: http://localhost:8000/admin
start "" http://localhost:8000/admin
".venv\Scripts\python.exe" -m uvicorn app.main:app --port 8000
pause
