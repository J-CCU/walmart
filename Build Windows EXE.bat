@echo off
setlocal EnableExtensions
title Build Walmart Label Printer.exe
cd /d "%~dp0"
echo.
echo  === Building Walmart Label Printer.exe ===
echo.

if not exist "Walmart Label Printer.py" (
  echo  "Walmart Label Printer.py" is missing. Keep this file in the same folder as it.
  goto :end
)

rem ---- find Python ----
set "PYEXE="
if exist "%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe" set "PYEXE=%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe"
if not defined PYEXE for /f "delims=" %%P in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PYEXE=%%P"
if not defined PYEXE for /f "delims=" %%P in ('python -c "import sys;print(sys.executable)" 2^>nul') do set "PYEXE=%%P"
if not defined PYEXE (
  echo  Python was not found. Install it from https://www.python.org/downloads/ and run this again.
  goto :end
)
echo  Python: %PYEXE%
echo.

rem ---- build ----
"%PYEXE%" -m pip --version >nul 2>nul || "%PYEXE%" -m ensurepip --upgrade
"%PYEXE%" -m pip install --upgrade --quiet pyinstaller pymupdf==1.28.2 pikepdf==10.18.3 pillow==13.0.0 pywin32==312 pystray==0.19.5
if errorlevel 1 ( echo  Could not install the build tools. & goto :end )

set "ICON="
if exist "icon.ico" set "ICON=--icon=%~dp0icon.ico"

"%PYEXE%" -m PyInstaller --onefile --windowed --noconfirm --clean ^
  --name "Walmart Label Printer" %ICON% ^
  --hidden-import pystray._win32 --hidden-import win32timezone ^
  --collect-all pymupdf --collect-all pikepdf ^
  --distpath "%~dp0." --workpath "%TEMP%\wlp_build" --specpath "%TEMP%\wlp_build" ^
  "Walmart Label Printer.py"
if errorlevel 1 ( echo. & echo  Build FAILED - see the messages above. & goto :end )

rem ---- quick check that the .exe starts and can read PDFs ----
"%~dp0Walmart Label Printer.exe" --version >nul 2>nul

echo.
echo  ==========================================================
echo   Done:  %~dp0Walmart Label Printer.exe
echo.
echo   Double-click it on the PC with the label printer to set it up.
echo   (No Python needed on that PC.)
echo  ==========================================================
explorer /select,"%~dp0Walmart Label Printer.exe"

:end
echo.
pause
