@echo off
chcp 936 >nul
title CodeFlow Í£Ö¹·þÎñ
cd /d "%~dp0"

rem Thin wrapper: stop is implemented in start_codeflow.bat so both ports and
rem the kill logic live in one single place.
call "%~dp0start_codeflow.bat" stop
