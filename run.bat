@echo off
setlocal

set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%src"

conda run --no-capture-output -n zoomIn python -m zoom_in_tool %*
