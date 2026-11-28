@echo off
chcp 65001 >nul
cd /d "%~dp0"
title PeakCut

where python >nul 2>nul || (
    echo.
    echo [ERROR] Python was not found in your PATH.
    echo Please install Python 3.10+ from https://www.python.org/downloads/
    echo and ensure "Add python.exe to PATH" is checked during setup.
    echo.
    pause
    exit /b 1
)

python -c "import fastapi, uvicorn, sqlalchemy, requests" >nul 2>nul || (
    echo.
    echo [ERROR] Required Python packages are missing.
    echo Please run install.bat to install the dependencies.
    echo.
    pause
    exit /b 1
)

where ffmpeg >nul 2>nul || (
    echo.
    echo [WARNING] FFmpeg is missing from PATH.
    echo Video clipping and audio processing need FFmpeg.
    echo Install it with:  winget install ffmpeg
    echo.
)

:: Disable console QuickEdit mode so clicking the window does not freeze execution
python -c "import sys, ctypes; k=ctypes.windll.kernel32; h=k.GetStdHandle(-10); m=ctypes.c_ulong(); k.GetConsoleMode(h, ctypes.byref(m)) and k.SetConsoleMode(h, (m.value & ~0x0040) | 0x0080)" >nul 2>nul

echo.
echo ========================================================
echo   PeakCut is starting at: http://127.0.0.1:8765
echo   Keep this window open while you use PeakCut.
echo   Closing this window stops the app.
echo ========================================================
echo.

python -m app.server --open

echo.
echo ========================================================
echo   PeakCut stopped.
echo   To reopen the app, run run.bat again.
echo   Web address: http://127.0.0.1:8765
echo ========================================================
echo.
pause
