@echo off
rem Start Rulebook at http://127.0.0.1:8000 (stop it with Ctrl+C).
cd /d "%~dp0"
start "" http://127.0.0.1:8000
uv run rulebook
