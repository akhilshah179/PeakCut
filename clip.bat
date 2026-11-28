@echo off
rem Command-line clipper (no web app): drag a video onto this file, or run it and paste a link.
chcp 65001 >nul
cd /d "%~dp0"
python clipper.py %*
pause
