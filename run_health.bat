@echo off
cd /d "C:\Users\admin\Desktop\Hunt\PWP_jobhunt"
if not exist out mkdir out
echo ======================================================== >> "out\health.log"
echo [%date% %time%] Running JobHunt daily health check... >> "out\health.log"
if exist .venv\Scripts\python.exe (
    call .venv\Scripts\python.exe -m jobhunt health --fix --notify --out out\health_report.json >> "out\health.log" 2>&1
) else (
    call python -m jobhunt health --fix --notify --out out\health_report.json >> "out\health.log" 2>&1
)
echo [%date% %time%] Health check finished with exit code %ERRORLEVEL% >> "out\health.log"
echo ======================================================== >> "out\health.log"
