@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PY_EXE="
call :try_py python
call :try_py python3
call :try_py "%LOCALAPPDATA%\Microsoft\WindowsApps\python.exe"
call :try_py "%LOCALAPPDATA%\Microsoft\WindowsApps\python3.12.exe"
call :try_py "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
call :try_py "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
call :try_py "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
call :try_py "C:\Python312\python.exe"
call :try_py "C:\Program Files\Python312\python.exe"

if defined PY_EXE goto :run_py

py -3 -c "import sys; sys.exit(0 if sys.version_info[0]==3 and sys.version_info[1] in (10,11,12,13,14) else 1)" >nul 2>nul
if not errorlevel 1 (
    py -3 -B -X utf8 tb710fu_tool.py %*
    goto :done
)

echo [ERROR] Python 3.10+ not found. Please install Python 3.12 x64 and check PATH.
goto :done

:run_py
"%PY_EXE%" -B -X utf8 tb710fu_tool.py %*
goto :done

:try_py
if defined PY_EXE exit /b 0
"%~1" -c "import sys; sys.exit(0 if sys.version_info[0]==3 and sys.version_info[1] in (10,11,12,13,14) else 1)" >nul 2>nul
if not errorlevel 1 set "PY_EXE=%~1"
exit /b 0

:done
pause
exit /b