# Miser audit tools (PowerShell). Usage: .\audit_tools.ps1 <command> [options]   e.g. .\audit_tools.ps1 selftest
# Uses the Windows "py" launcher if present (newest Python 3), else "python". Python 3.10+ is required.
$tool = Join-Path $PSScriptRoot "audit_tools.py"
if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 $tool @args
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    & python $tool @args
} else {
    Write-Error "Python was not found. Install Python 3.10+ or ask IT for it (see README.md, 'Before you start')."
    exit 2
}
exit $LASTEXITCODE
