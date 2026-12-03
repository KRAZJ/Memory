@echo off
setlocal
set "PY="
for /d %%D in ("%USERPROFILE%\.dsh\dsh-runtimes\*") do if exist "%%D\dependencies\python\python.exe" set "PY=%%D\dependencies\python\python.exe"
if not defined PY set "PY=python"
start "" /min "%PY%" "%~dp0local-relay.py" >> "%USERPROFILE%\.dsh\local-relay.log" 2>&1
endlocal
