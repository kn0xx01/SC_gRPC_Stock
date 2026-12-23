@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%~dp0motor_editor.py"
) else (
    start "" python "%~dp0motor_editor.py"
)
