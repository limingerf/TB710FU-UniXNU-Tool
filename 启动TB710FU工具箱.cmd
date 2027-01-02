@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "BASE=%~dp0"
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONUTF8=1"
set "PYTHONNOUSERSITE=1"
set "RUNNER="
if exist "%BASE%runtime\python.exe" (
    set "RUNNER=%BASE%runtime\python.exe"
    set "TCL_LIBRARY=%BASE%runtime\tcl\tcl8.6"
    set "TK_LIBRARY=%BASE%runtime\tcl\tk8.6"
    goto run
)
call :check python
call :check "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
call :check "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
call :check "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
call :check "C:\Python313\python.exe"
if defined RUNNER goto run
py -3 -c "import tkinter,tomllib,struct; assert struct.calcsize('P')==8" >nul 2>nul
if errorlevel 1 goto missing
py -3 -B -s -X utf8 "%BASE%tb710fu_tool.py" %*
goto done

:check
if defined RUNNER exit /b 0
"%~1" -c "import tkinter,tomllib,struct; assert struct.calcsize('P')==8" >nul 2>nul
if not errorlevel 1 set "RUNNER=%~1"
exit /b 0

:run
"%RUNNER%" -B -s -X utf8 "%BASE%tb710fu_tool.py" %*
:done
set "RC=%errorlevel%"
if not "%RC%"=="0" if "%~1"=="" pause
exit /b %RC%

:missing
echo 请完整解压 Windows x64 免安装包，或安装带 Tcl/Tk 的 64 位 Python 3.11 及以上版本。
if "%~1"=="" pause
exit /b 2
