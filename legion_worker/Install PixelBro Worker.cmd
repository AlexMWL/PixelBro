@echo off
rem Double-click to install and set up the PixelBro Worker (runs install.ps1, then setup.ps1).
setlocal
cd /d "%~dp0"
echo.
echo  PixelBro Worker - lets PixelBro on your Mac use this PC's NVIDIA GPU.
echo  This downloads about 35 GB and takes a while. You can run it again at any time:
echo  finished steps are skipped.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
if errorlevel 1 goto failed
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
if errorlevel 1 goto failed
echo.
pause
exit /b 0
:failed
echo.
echo  Something went wrong - see the messages above. Fix it and run this again.
pause
exit /b 1
