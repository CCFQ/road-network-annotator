@echo off
cd /d "%~dp0"
python road_annotator.py %*
if errorlevel 1 pause

