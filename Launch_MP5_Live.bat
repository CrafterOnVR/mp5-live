@echo off
title MP5 Live — CBF Livestreaming Platform
cd /d "%~dp0"
start "" http://127.0.0.1:8787
python mp5_live.py
