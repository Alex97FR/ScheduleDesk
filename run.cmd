@echo off
setlocal
cd /d "%~dp0"
if exist "dist-native\release-scheduledesk\ScheduleDesk.exe" (
  start "" "dist-native\release-scheduledesk\ScheduleDesk.exe"
  exit /b 0
)
echo Native desktop build not found. Run build_windows.cmd first.
pause
