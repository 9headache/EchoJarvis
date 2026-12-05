@echo off
setlocal EnableExtensions
title EchoJarvis Setup

rem 1. Re-launch as administrator (UAC prompt) if needed
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Asking Windows for administrator permission...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
cd /d "%~dp0"

echo.
echo  EchoJarvis Setup
echo.

rem 2. Find Python
set "PYDIR="
for /f "usebackq delims=" %%P in (`python -c "import sys, os; print(os.path.dirname(sys.executable))" 2^>nul`) do set "PYDIR=%%P"
if not defined PYDIR (
    for /f "usebackq delims=" %%P in (`py -3 -c "import sys, os; print(os.path.dirname(sys.executable))" 2^>nul`) do set "PYDIR=%%P"
)
if not defined PYDIR goto :nopython
if not exist "%PYDIR%\pythonw.exe" goto :nopython

"%PYDIR%\python.exe" -c "import sys; sys.exit(sys.version_info < (3, 11))"
if %errorlevel% neq 0 goto :oldpython
echo [OK] Python found: %PYDIR%

rem 3. Firewall rules (Private networks only)
echo [..] Adding Windows Firewall rules (Private networks only)...
call :rule "EchoJarvis SSDP (pythonw)" "%PYDIR%\pythonw.exe" UDP 1900
call :rule "EchoJarvis SSDP (python)"  "%PYDIR%\python.exe"  UDP 1900
rem Same rule names as older versions, so this also removes their old port 80 rule.
call :rule "EchoJarvis HTTP (pythonw)" "%PYDIR%\pythonw.exe" TCP 12340-12399
call :rule "EchoJarvis HTTP (python)"  "%PYDIR%\python.exe"  TCP 12340-12399
echo [OK] Firewall rules added: UDP 1900 and TCP 12340-12399.

rem 4. Are the device ports (12340-12399) free?
set "PORTPID="
set "PORTADDR="
for /f "tokens=2,5" %%A in ('netstat -ano -p tcp ^| findstr /R /C:"TCP  *[0-9.]*:123[4-9][0-9]  .*LISTENING"') do (
    set "PORTADDR=%%A"
    set "PORTPID=%%B"
)
if defined PORTPID goto :portbusy
echo [OK] TCP ports 12340-12399 are free.

rem 5. Network profile reminder
echo.
echo     Your current network type ^(must be "Private" for the Echo to see this PC^):
powershell -NoProfile -Command "Get-NetConnectionProfile | ForEach-Object { '       ' + $_.Name + '  ->  ' + $_.NetworkCategory }"
echo     To change it: Settings ^> Network ^& internet ^> Wi-Fi/Ethernet ^> your network ^> Private.
echo.

rem 6. Launch
if not exist "%~dp0echo_jarvis.pyw" (
    echo [!] echo_jarvis.pyw was not found next to Setup.bat.
    goto :fail
)
start "" "%PYDIR%\pythonw.exe" "%~dp0echo_jarvis.pyw"
echo [OK] EchoJarvis is starting - look for its icon in the system tray.
echo.
echo     Next: say "Alexa, discover devices" ^(or use the Alexa app: Devices ^> + ^> Add Device ^> Other^).
echo     Next time just double-click Start_EchoJarvis.bat ^(no admin needed^), or
echo     right-click the tray icon and tick "Start with Windows".
echo.
pause
exit /b 0

:nopython
echo [!] Python 3.11+ was not found.
echo     Install it from https://www.python.org/downloads/ and tick
echo     "Add python.exe to PATH" during setup, then run Setup.bat again.
goto :fail

:portbusy
echo.
echo [!] A port EchoJarvis uses is already taken: %PORTADDR%
tasklist /FI "PID eq %PORTPID%" /FO LIST | findstr /B /C:"Image Name" /C:"PID"
echo.
echo     If the program above is pythonw.exe, EchoJarvis is probably already running
echo     (check the system tray). Otherwise close that program, or give your devices
echo     other "port" numbers in devices.json, and run Setup again.
goto :fail

:oldpython
echo [!] Python 3.11 or newer is required. Found an older version in:
echo     %PYDIR%
echo     Get the latest from https://www.python.org/downloads/
goto :fail

:fail
echo.
pause
exit /b 1

rem helper: :rule "name" "program" protocol port
:rule
netsh advfirewall firewall delete rule name=%1 >nul 2>&1
if not exist "%~2" exit /b 0
netsh advfirewall firewall add rule name=%1 dir=in action=allow program="%~2" protocol=%3 localport=%4 profile=private enable=yes >nul
if %errorlevel% neq 0 echo [!] Could not add firewall rule %1
exit /b 0
