@echo off
setlocal
if "%PYTHON%"=="" set PYTHON=python

if "%1"=="" goto all
if "%1"=="all" goto all
if "%1"=="html" goto html
if "%1"=="latexpdf" goto latexpdf
if "%1"=="clean" goto clean

echo Usage: make.bat [all^|html^|latexpdf^|clean]
exit /b 1

:all
%PYTHON% "%~dp0build_docs.py"
exit /b %ERRORLEVEL%

:html
%PYTHON% "%~dp0build_docs.py" --html-only
exit /b %ERRORLEVEL%

:latexpdf
%PYTHON% "%~dp0build_docs.py" --pdf-only
exit /b %ERRORLEVEL%

:clean
if exist "%~dp0_build" rmdir /s /q "%~dp0_build"
if exist "%~dp0pdf\OpenCapture.pdf" del /f /q "%~dp0pdf\OpenCapture.pdf"
exit /b 0
