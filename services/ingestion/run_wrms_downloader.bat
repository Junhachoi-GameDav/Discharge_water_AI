@echo off
setlocal

where pythonw >nul 2>nul
if errorlevel 1 goto console_python

pythonw "%~dp0wrms_gui.py"
if not errorlevel 1 exit /b 0

:console_python
python "%~dp0wrms_gui.py"
if errorlevel 1 (
  echo.
  echo The GUI could not start. Check the Python installation message above.
  pause
)
