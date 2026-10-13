@echo off
rem Miser audit tools (Command Prompt). Usage: audit_tools.bat <command> [options]   e.g. audit_tools.bat selftest
rem Uses the Windows "py" launcher if present (newest Python 3), else "python". Python 3.10+ is required.
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 "%~dp0audit_tools.py" %*
    exit /b %errorlevel%
)
where python >nul 2>nul
if %errorlevel%==0 (
    python "%~dp0audit_tools.py" %*
    exit /b %errorlevel%
)
echo Python was not found. Install Python 3.10+ or ask IT for it (see README.md, "Before you start").
exit /b 2
