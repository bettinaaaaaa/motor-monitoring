@echo off
REM =============================================================
REM  Motor Condition Monitoring Dashboard
REM  Windows launcher — double-click to start
REM =============================================================
REM  Requires:
REM    pip install -r requirements.txt
REM  Make sure config.yaml is correct before running.
REM =============================================================

REM  ── Full path to your Python installation ────────────────────────────────
set PYTHON=C:\Users\betti\AppData\Local\Programs\Python\Python310\python.exe

echo.
echo  ============================================================
echo   Motor Condition Monitoring Dashboard
echo   Motor 1: REAL sensors   Motori 2-5: MOCK / Simulated
echo  ============================================================
echo.

REM  Move to the folder where this .bat file lives
cd /d "%~dp0"

REM  ── 0. Install / verify dependencies ──────────────────────────────────────
echo  [0] Checking dependencies...
%PYTHON% -m pip install -r requirements.txt --quiet --no-warn-script-location
echo  [OK] Dependencies ready.
echo.

REM  ── 1. Start the RDL850 vibration receiver in a new window ────────────────
echo  [1] Starting RDL850 vibration receiver (port 5000)...
start "Vibration Receiver" %PYTHON% vibration_flask_server.py

timeout /t 2 /nobreak >nul

REM  ── 2. Start the FastAPI + SSE dashboard server ────────────────────────────
echo  [2] Starting Motor Condition Monitoring API server (port 8000)...
echo.
echo  Dashboard will open at:  http://localhost:8000
echo.

%PYTHON% api_server.py

pause
