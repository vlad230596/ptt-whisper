@echo off
REM Starts push-to-talk dictation with no console window.
REM Hold F1 to dictate, F2 to show or hide the review window. Settings/Review/Quit are
REM tray-menu clicks only.
REM
REM Uses the venv's pythonw.exe directly, so startup costs nothing. After changing
REM dependencies in pyproject.toml, run `uv sync` once.
REM
REM `--hide-console` is what makes the first line of this file true. `start` cannot pass
REM CREATE_NO_WINDOW, and under uv the venv's pythonw.exe is a console-subsystem
REM trampoline (see service.py), so the shell gives it a real console window that would
REM otherwise sit there for as long as the app runs. The app hides its own; see
REM cli._hide_own_console.
REM
REM For a console with live logs and tracebacks, use Dev.cmd instead.
start "" /D "%~dp0" "%~dp0.venv\Scripts\pythonw.exe" -m pushtotalk run --hide-console
