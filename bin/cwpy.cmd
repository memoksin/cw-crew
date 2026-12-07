@echo off
setlocal
set "PYTHONPATH=%~dp0..;%PYTHONPATH%"
where py >nul 2>nul && py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" 2>nul && (py -3 -m cwcrew %* & exit /b)
where python >nul 2>nul && python -c "import sys; sys.exit(sys.version_info < (3, 11))" 2>nul && (python -m cwcrew %* & exit /b)
where uv >nul 2>nul && (uv run -q --no-project --python 3.11 python -m cwcrew %* & exit /b)
echo cw-crew needs Python 3.11+ (or uv): https://docs.astral.sh/uv/getting-started/installation/ 1>&2
exit /b 127
