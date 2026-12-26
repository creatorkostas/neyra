@echo off
rem Usage: build.bat [--onefile | --dir] [scripts/build.py options, e.g. --skip-download --jobs=8]
rem   --onefile  one self-extracting executable (default)
rem   --dir      a folder with the executable and its files
setlocal
cd /d "%~dp0"
set "args=%*"
if defined args set "args=%args:--dir=--standalone%"
uv run --locked --extra build python scripts/build.py %args%
