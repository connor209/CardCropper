@echo off
rem CardCropper launcher — for machines where Smart App Control blocks the .exe.
rem
rem Windows 11's Smart App Control refuses to run unsigned executables and has
rem no "run anyway" — Microsoft's own documentation says there is no way to
rem bypass it for an individual app. It governs EXECUTABLES, though, not
rem scripts, so this file starts the app through Python's own pythonw.exe,
rem which is signed by the Python Software Foundation and trusted already.
rem
rem Double-click it. The first run installs Pillow and numpy; later runs just
rem open the window.

cd /d "%~dp0"

rem The interpreter. A machine often has more than one Python - py's newest,
rem one on PATH, a Store copy - and the first found may have been installed
rem without Tk, which the window needs. So try each and keep the first that
rem can import tkinter; remember any that runs at all, to name it if none can.
set "CONSOLE="
set "ANYPY="
for %%P in ("py -3" "python" "py -3.13" "py -3.12" "py -3.11" "py -3.10" "py -3.14" "py -3.9") do (
    if not defined CONSOLE call :try %%P
)

if not defined CONSOLE if not defined ANYPY (
    echo.
    echo   Python is not installed, or is not on PATH.
    echo.
    echo   Install it from  https://www.python.org/downloads/windows/
    echo   and tick "Add python.exe to PATH" in the installer.
    echo.
    echo   Then run this file again.
    echo.
    pause
    exit /b 1
)

rem Tk is an option in the Python installer that people untick, and without it
rem the app fails on import with no window to show the error in - which looks
rem exactly like nothing happening, the very symptom this launcher exists to
rem avoid. Say which Python was found, and where, so the right one is fixed.
if not defined CONSOLE (
    echo.
    echo   No Python on this computer has Tk, so the window cannot open.
    echo   Found:
    %ANYPY% -c "import sys; print('    Python', sys.version.split()[0], 'at', sys.executable)"
    echo.
    echo   Fix: open Settings - Apps - Installed apps, find that Python,
    echo   choose Modify, and tick "tcl/tk and IDLE". Or install Python
    echo   afresh from https://www.python.org/downloads/windows/ with
    echo   "tcl/tk and IDLE" ticked, then run this file again.
    echo.
    pause
    exit /b 1
)

rem The windowed interpreter beside the chosen one, so no console sits behind
rem the app. Falls back to the console interpreter if there is none.
set "LAUNCH="
for /f "usebackq delims=" %%W in (`%CONSOLE% -c "import os, sys; print(os.path.join(os.path.dirname(sys.executable), 'pythonw.exe'))"`) do set "LAUNCH=%%W"
if defined LAUNCH if not exist "%LAUNCH%" set "LAUNCH="
if defined LAUNCH (set LAUNCH="%LAUNCH%") else (set "LAUNCH=%CONSOLE%")

%CONSOLE% -c "import PIL, numpy" >nul 2>&1
if errorlevel 1 (
    echo.
    echo   First run — installing Pillow and numpy. This takes a minute.
    echo.
    %CONSOLE% -m pip install --user --disable-pip-version-check -r requirements.txt
    if errorlevel 1 (
        echo.
        echo   Installing the dependencies failed. The message above says why.
        echo.
        pause
        exit /b 1
    )
)

rem The build checks the launcher picks an interpreter without opening the app.
if defined CARDCROPPER_DRYRUN (
    echo CONSOLE=%CONSOLE%
    echo LAUNCH=%LAUNCH%
    exit /b 0
)

start "CardCropper" %LAUNCH% -m cardcropper
exit /b 0

rem One candidate interpreter: does it run, and does it have Tk?
:try
%~1 -c "pass" >nul 2>&1 || exit /b 0
if not defined ANYPY set "ANYPY=%~1"
%~1 -c "import tkinter; tkinter.Tcl()" >nul 2>&1 && set "CONSOLE=%~1"
exit /b 0
