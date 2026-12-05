@echo off
rem Starts EchoJarvis silently in the system tray (no admin rights needed).
where pythonw.exe >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw.exe "%~dp0echo_jarvis.pyw"
    exit /b 0
)
where pyw.exe >nul 2>&1
if %errorlevel%==0 (
    start "" pyw.exe -3 "%~dp0echo_jarvis.pyw"
    exit /b 0
)
echo Python was not found. Install Python 3.11+ from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" during setup.
pause
exit /b 1
