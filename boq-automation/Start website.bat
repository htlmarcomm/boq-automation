@echo off
cd /d "%~dp0backend"
echo BOQ website starting. Colleagues open  http://%COMPUTERNAME%:8080  (or this PC's IP address).
echo Keep this window open. Close it to stop the website.
.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8080
