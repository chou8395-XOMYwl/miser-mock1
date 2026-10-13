#!/usr/bin/env pwsh
# Start the core service. Works on Windows PowerShell and PowerShell Core (macOS/Linux).
$ErrorActionPreference = 'Stop'
$Dir = Split-Path -Parent $MyInvocation.MyCommand.Path

# Prefer the repo venv, then fall back to python/python3 on PATH.
if (Test-Path "$Dir/.venv/Scripts/python.exe") {
    $Py = "$Dir/.venv/Scripts/python.exe"
} elseif (Test-Path "$Dir/.venv/bin/python") {
    $Py = "$Dir/.venv/bin/python"
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $Py = "python"
} else {
    $Py = "python3"
}

Set-Location "$Dir/core"
& $Py -m uvicorn main:app --reload
