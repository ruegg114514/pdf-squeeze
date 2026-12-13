@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title scanpdf
color 0B

echo.
echo   ============================================
echo    scanpdf  -  scan PDF extreme compressor
echo   ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo   [X] Python not found in PATH.
  echo       Install Python 3.10+ from https://python.org
  echo.
  pause
  exit /b 1
)

python -c "import fitz, PIL, numpy" >nul 2>nul
if errorlevel 1 (
  echo   [*] Installing dependencies ^(pymupdf pillow numpy^)...
  python -m pip install --quiet pymupdf pillow numpy
  if errorlevel 1 (
    echo   [X] pip install failed.
    pause
    exit /b 1
  )
  echo   [OK] dependencies ready.
)

echo   [*] checking environment...
python -m scanpdf doctor
if errorlevel 1 (
  echo.
  echo   [!] jbig2enc missing - install TeX Live or set --jbig2 path.
  echo       The web UI will start anyway, but compression will fail.
  echo.
)

set PORT=8765
:findport
netstat -ano | findstr /r /c:"127.0.0.1:!PORT! .*LISTENING" >nul 2>nul
if not errorlevel 1 (
  set /a PORT=PORT+1
  if !PORT! gtr 8799 (
    echo   [X] no free port in 8765-8799
    pause
    exit /b 1
  )
  goto findport
)

echo.
echo   [*] starting web UI on http://127.0.0.1:!PORT!/
echo   [*] browser will open automatically.
echo   [*] close this window or press Ctrl+C to stop.
echo.
python -m scanpdf serve --port !PORT!
echo.
echo   server stopped.
pause
