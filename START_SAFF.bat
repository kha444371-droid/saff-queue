@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Starting SAFF Queue Platform...
py -3 server.py
pause
