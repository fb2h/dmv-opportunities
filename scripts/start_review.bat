@echo off
REM Local review launcher for Windows. Does not publish the public website.
set "WS=%~1"
if "%WS%"=="" set "WS=%USERPROFILE%\DMVReview"
set "PUBLIC=%~2"
cd /d "%~dp0.."
where py >nul 2>&1 && set "PY=py -3" || set "PY=python"
if "%PUBLIC%"=="" (
  %PY% scripts\review_tool.py --workspace "%WS%" serve
) else (
  %PY% scripts\review_tool.py --workspace "%WS%" serve --public-root "%PUBLIC%"
)
