$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$env:PYTHONPATH = Join-Path $Root "src"

conda run --no-capture-output -n zoomIn python -m zoom_in_tool @args
