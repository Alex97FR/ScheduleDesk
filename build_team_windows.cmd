@echo off
setlocal
cd /d "%~dp0"

set "NO_PAUSE="
set "CREDS_SOURCE="
for %%A in (%*) do (
  if /I "%%~A"=="--no-pause" (
    set "NO_PAUSE=1"
  ) else if not defined CREDS_SOURCE (
    set "CREDS_SOURCE=%%~A"
  )
)
if not defined CREDS_SOURCE set "CREDS_SOURCE=%LOCALAPPDATA%\ScheduleDesk\credentials.json"

if not exist VERSION (
  echo VERSION file not found.
  goto failed
)
set "APP_VERSION="
for /f "usebackq delims=" %%V in ("VERSION") do if not defined APP_VERSION set "APP_VERSION=%%V"
if not defined APP_VERSION (
  echo VERSION file is empty.
  goto failed
)
if not exist "%CREDS_SOURCE%" (
  echo [ERROR] Google OAuth credentials file not found: "%CREDS_SOURCE%"
  goto failed
)

where npm >nul 2>nul
if errorlevel 1 (
  echo Node.js 20+ and npm are required on the build machine.
  goto failed
)
for /f "delims=" %%I in ('where.exe node.exe 2^>nul') do if not defined NODE_EXE set "NODE_EXE=%%I"
if not defined NODE_EXE (
  echo Could not locate node.exe.
  goto failed
)

call npm ci --omit=dev --prefix whatsapp-bridge
if errorlevel 1 goto failed
if not exist .build-venv\Scripts\python.exe (
  echo Build virtual environment missing. Run build_windows.cmd once first.
  goto failed
)
.build-venv\Scripts\python.exe -m pip install -r build-requirements.txt
if errorlevel 1 goto failed

if not exist build-team mkdir build-team
if not exist dist-team\backend-stage mkdir dist-team\backend-stage

.build-venv\Scripts\python.exe -c "import json,sys; p=json.loads(open(sys.argv[1],encoding='utf-8').read()); d=p.get('installed') or p.get('web') or {}; assert isinstance(d,dict) and d.get('client_id') and d.get('client_secret'); print('Validated team OAuth client:', d['client_id'][:12] + '...')" "%CREDS_SOURCE%"
if errorlevel 1 goto failed
copy /y "%CREDS_SOURCE%" "build-team\bundled_google_oauth.json" >nul
if errorlevel 1 goto failed

.build-venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed --name ScheduleDesk-Backend --distpath dist-team\backend-stage --workpath build-team\pyinstaller --add-binary "%NODE_EXE%;." --add-data "whatsapp-bridge;whatsapp-bridge" --add-data "terminology.example.json;." --add-data "VERSION;." --add-data "build-team\bundled_google_oauth.json;." app.py
if errorlevel 1 goto failed

set "APPDATA=%~dp0.nuget-user"
if not exist .nuget-user\NuGet mkdir .nuget-user\NuGet
copy /y desktop-native\NuGet.Config .nuget-user\NuGet\NuGet.Config >nul
dotnet restore desktop-native\ScheduleDesk.Desktop.csproj --configfile desktop-native\NuGet.Config
if errorlevel 1 goto failed
dotnet publish desktop-native\ScheduleDesk.Desktop.csproj -c Release --no-restore -p:UseAppHost=false -o dist-team\release-scheduledesk
if errorlevel 1 goto failed
copy /y dist-team\backend-stage\ScheduleDesk-Backend.exe dist-team\release-scheduledesk\ScheduleDesk-Backend.exe >nul
if errorlevel 1 goto failed
powershell -NoProfile -ExecutionPolicy Bypass -File desktop-native\package-dotnet-runtime.ps1 -Destination dist-team\release-scheduledesk\runtime
if errorlevel 1 goto failed

powershell -NoProfile -ExecutionPolicy Bypass -Command "Set-Content -LiteralPath 'dist-team\GeneratedVersionInfo.cs' -Encoding UTF8 -Value (@('using System.Reflection;', '[assembly: AssemblyVersion(\"%APP_VERSION%.0\")]', '[assembly: AssemblyFileVersion(\"%APP_VERSION%.0\")]', '[assembly: AssemblyInformationalVersion(\"%APP_VERSION%\")]') -join [Environment]::NewLine)"
if errorlevel 1 goto failed

set "FW_BIN=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319"
"%FW_BIN%\csc.exe" /nologo /codepage:65001 /target:winexe /reference:System.Windows.Forms.dll /win32icon:desktop-native\Assets\ScheduleDesk.ico /out:dist-team\release-scheduledesk\ScheduleDesk.exe desktop-native\Launcher.cs dist-team\GeneratedVersionInfo.cs
if errorlevel 1 goto failed
copy /y README.md dist-team\release-scheduledesk\README.md >nul
if errorlevel 1 goto failed

"%FW_BIN%\csc.exe" /nologo /codepage:65001 /platform:x64 /target:winexe /reference:"%FW_BIN%\System.Windows.Forms.dll" /reference:"%FW_BIN%\System.Drawing.dll" /reference:"%FW_BIN%\System.IO.Compression.dll" /reference:"%FW_BIN%\System.IO.Compression.FileSystem.dll" /win32icon:desktop-native\Assets\ScheduleDesk.ico /out:dist-team\SingleFileStub.exe desktop-native\Packager\BundleHeader.cs desktop-native\Packager\BundleExtractor.cs desktop-native\Packager\BundleMaintenance.cs desktop-native\Packager\SingleFileEntry.cs dist-team\GeneratedVersionInfo.cs
if errorlevel 1 goto failed
powershell -NoProfile -ExecutionPolicy Bypass -File desktop-native\Packager\build-single-exe.ps1 -ReleaseDir dist-team\release-scheduledesk -StubExePath dist-team\SingleFileStub.exe -StagingZipPath dist-team\ScheduleDesk-Windows.zip -OutputExePath dist-team\ScheduleDesk-Team.exe
if errorlevel 1 goto failed

set "ISCC_EXE="
if exist ".runtime-tools\inno-setup\ISCC.exe" set "ISCC_EXE=%~dp0.runtime-tools\inno-setup\ISCC.exe"
if not defined ISCC_EXE for /f "delims=" %%I in ('where.exe iscc.exe 2^>nul') do if not defined ISCC_EXE set "ISCC_EXE=%%I"
if not defined ISCC_EXE if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not defined ISCC_EXE (
  echo Inno Setup 6 ^(ISCC.exe^) was not found.
  goto failed
)
"%ISCC_EXE%" /Q "/DAppVersion=%APP_VERSION%" "/DReleaseDir=%~dp0dist-team\release-scheduledesk" "/DOutputDir=%~dp0dist-team" "/DOutputName=ScheduleDesk-Team-Setup-v%APP_VERSION%" desktop-native\Packager\ScheduleDesk.iss
if errorlevel 1 goto failed

call :cleanup
echo.
echo [PRIVATE TEAM BUILD - DO NOT PUBLISH PUBLICLY]
echo Team Setup installer: dist-team\ScheduleDesk-Team-Setup-v%APP_VERSION%.exe
echo Team Single-file exe: dist-team\ScheduleDesk-Team.exe
if not defined NO_PAUSE pause
exit /b 0

:cleanup
if exist "build-team\bundled_google_oauth.json" del /f /q "build-team\bundled_google_oauth.json" >nul 2>nul
if exist "dist-team\SingleFileStub.exe" del /f /q "dist-team\SingleFileStub.exe" >nul 2>nul
if exist "dist-team\GeneratedVersionInfo.cs" del /f /q "dist-team\GeneratedVersionInfo.cs" >nul 2>nul
if exist "dist-team\ScheduleDesk-Windows.zip" del /f /q "dist-team\ScheduleDesk-Windows.zip" >nul 2>nul
exit /b 0

:failed
call :cleanup
echo.
echo Team build failed. Review the error above.
if not defined NO_PAUSE pause
exit /b 1
