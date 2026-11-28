@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul || (echo Python was not found. Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH". & pause & exit /b 1)
python -m pip install --upgrade pip
python -m pip install -r requirements.txt || (echo. & echo Installing the Python packages failed - see the messages above. & pause & exit /b 1)
if not exist ".env" copy ".env.example" ".env" >nul
where ffmpeg >nul 2>nul || (echo. & echo FFmpeg is missing. Run:  winget install ffmpeg   then open a NEW window and run install.bat again.)
echo.
echo Done. Double-click run.bat to open PeakCut.
pause
