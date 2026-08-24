@echo off
REM Same app, but with a console attached so log lines and tracebacks are visible.
REM Quit from the tray menu; closing this window also kills it.
cd /d "%~dp0"
uv run python -m pushtotalk
