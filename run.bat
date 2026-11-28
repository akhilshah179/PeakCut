@echo off
chcp 65001 >nul
cd /d "%~dp0"
title PeakCut
python -m app.server --open
pause
