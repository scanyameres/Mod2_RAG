@echo off
rem Update data/library.db from the documents in library/ (no embeddings; see README).
cd /d "%~dp0"
uv run python -m rulebook.build_library %*
pause
