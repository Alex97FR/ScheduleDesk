@echo off
setlocal
cd /d "%~dp0"
set "NO_PAUSE="
if /I "%~1"=="--no-pause" set "NO_PAUSE=1"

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

if exist "dist-native\release-scheduledesk\ScheduleDesk.App.dll" (
  powershell -NoProfile -Command "try { $s=[System.IO.File]::Open('dist-native\release-scheduledesk\ScheduleDesk.App.dll','Open','ReadWrite','None'); $s.Close() } catch { exit 1 }"
  if errorlevel 1 (
    echo [ERROR] dist-native\release-scheduledesk\ScheduleDesk.App.dll is currently locked by a running process.
    echo Please close ScheduleDesk before building.
    goto failed
  )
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
"%NODE_EXE%" -e "if(Number(process.versions.node.split('.')[0])<20)process.exit(1)"
if errorlevel 1 (
  echo Node.js 20+ is required to build the WhatsApp bridge.
  goto failed
)

if not exist whatsapp-bridge\package-lock.json (
  call npm install --package-lock-only --omit=dev --prefix whatsapp-bridge
  if errorlevel 1 goto failed
)
call npm ci --omit=dev --prefix whatsapp-bridge
if errorlevel 1 goto failed

if not exist .build-venv\Scripts\python.exe (
  where uv >nul 2>nul
  if errorlevel 1 (
    where py >nul 2>nul
    if errorlevel 1 (
      echo Install uv or Python 3.10+ with the Windows Python Launcher on the build machine.
      goto failed
    )
    py -3 -m venv .build-venv
    if errorlevel 1 goto failed
  ) else (
    set "UV_CACHE_DIR=%~dp0.uv-cache-scheduledesk-build"
    set "UV_PYTHON_INSTALL_DIR=%~dp0.runtime-tools\python"
    uv python install 3.12
    if errorlevel 1 goto failed
    uv venv --seed --python 3.12 .build-venv
    if errorlevel 1 goto failed
  )
)
.build-venv\Scripts\python.exe -m pip install -r build-requirements.txt
if errorlevel 1 goto failed

if not exist dist-native\backend-stage mkdir dist-native\backend-stage
.build-venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed --name ScheduleDesk-Backend --distpath dist-native\backend-stage --workpath build-native --add-binary "%NODE_EXE%;." --add-data "whatsapp-bridge;whatsapp-bridge" --add-data "terminology.example.json;." --add-data "VERSION;." app.py
if errorlevel 1 goto failed

set "APPDATA=%~dp0.nuget-user"
if not exist .nuget-user\NuGet mkdir .nuget-user\NuGet
copy /y desktop-native\NuGet.Config .nuget-user\NuGet\NuGet.Config >nul
dotnet restore desktop-native\ScheduleDesk.Desktop.csproj --configfile desktop-native\NuGet.Config
if errorlevel 1 goto failed
dotnet publish desktop-native\ScheduleDesk.Desktop.csproj -c Release --no-restore -p:UseAppHost=false -o dist-native\release-scheduledesk
if errorlevel 1 goto failed
copy /y dist-native\backend-stage\ScheduleDesk-Backend.exe dist-native\release-scheduledesk\ScheduleDesk-Backend.exe >nul
if errorlevel 1 goto failed
if not exist "%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" (
  echo The .NET Framework 4.x C# compiler was not found.
  goto failed
)
powershell -NoProfile -ExecutionPolicy Bypass -File desktop-native\package-dotnet-runtime.ps1 -Destination dist-native\release-scheduledesk\runtime
if errorlevel 1 goto failed
powershell -NoProfile -ExecutionPolicy Bypass -Command "Set-Content -LiteralPath 'dist-native\GeneratedVersionInfo.cs' -Encoding UTF8 -Value (@('using System.Reflection;', '[assembly: AssemblyVersion(\"%APP_VERSION%.0\")]', '[assembly: AssemblyFileVersion(\"%APP_VERSION%.0\")]', '[assembly: AssemblyInformationalVersion(\"%APP_VERSION%\")]') -join [Environment]::NewLine)"
if errorlevel 1 goto failed
"%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /codepage:65001 /target:winexe /reference:System.Windows.Forms.dll /win32icon:desktop-native\Assets\ScheduleDesk.ico /out:dist-native\release-scheduledesk\ScheduleDesk.exe desktop-native\Launcher.cs dist-native\GeneratedVersionInfo.cs
if errorlevel 1 goto failed
copy /y README.md dist-native\release-scheduledesk\README.md >nul
if errorlevel 1 goto failed

set "FW_BIN=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319"
"%FW_BIN%\csc.exe" /nologo /codepage:65001 /platform:x64 /target:winexe /reference:"%FW_BIN%\System.Windows.Forms.dll" /reference:"%FW_BIN%\System.Drawing.dll" /reference:"%FW_BIN%\System.IO.Compression.dll" /reference:"%FW_BIN%\System.IO.Compression.FileSystem.dll" /win32icon:desktop-native\Assets\ScheduleDesk.ico /out:dist-native\SingleFileStub.exe desktop-native\Packager\BundleHeader.cs desktop-native\Packager\BundleExtractor.cs desktop-native\Packager\BundleMaintenance.cs desktop-native\Packager\SingleFileEntry.cs dist-native\GeneratedVersionInfo.cs
if errorlevel 1 goto failed
powershell -NoProfile -ExecutionPolicy Bypass -File desktop-native\Packager\build-single-exe.ps1 -ReleaseDir dist-native\release-scheduledesk -StubExePath dist-native\SingleFileStub.exe -StagingZipPath dist-native\ScheduleDesk-Windows.zip -OutputExePath dist-native\ScheduleDesk.exe
if errorlevel 1 goto failed
if exist "dist-native\SingleFileStub.exe" del /f /q "dist-native\SingleFileStub.exe" >nul 2>nul
if exist "dist-native\GeneratedVersionInfo.cs" del /f /q "dist-native\GeneratedVersionInfo.cs" >nul 2>nul

set "ISCC_EXE="
if exist ".runtime-tools\inno-setup\ISCC.exe" set "ISCC_EXE=%~dp0.runtime-tools\inno-setup\ISCC.exe"
if not defined ISCC_EXE for /f "delims=" %%I in ('where.exe iscc.exe 2^>nul') do if not defined ISCC_EXE set "ISCC_EXE=%%I"
if not defined ISCC_EXE if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not defined ISCC_EXE if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC_EXE if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC_EXE (
  echo Inno Setup 6 ^(ISCC.exe^) was not found.
  goto failed
)
"%ISCC_EXE%" /Q "/DAppVersion=%APP_VERSION%" "/DReleaseDir=%~dp0dist-native\release-scheduledesk" "/DOutputDir=%~dp0dist-native" desktop-native\Packager\ScheduleDesk.iss
if errorlevel 1 goto failed

if exist "dist-native\release-updated" rmdir /s /q "dist-native\release-updated" >nul 2>nul
if exist "dist-native\release-v3" rmdir /s /q "dist-native\release-v3" >nul 2>nul
if exist "dist-native\release-v4" rmdir /s /q "dist-native\release-v4" >nul 2>nul
if exist "dist-native\release-v5" rmdir /s /q "dist-native\release-v5" >nul 2>nul
if exist "dist-native\release-v6" rmdir /s /q "dist-native\release-v6" >nul 2>nul
if exist "dist-native\release-v7" rmdir /s /q "dist-native\release-v7" >nul 2>nul
if exist "dist-native\release-v8" rmdir /s /q "dist-native\release-v8" >nul 2>nul
if exist "dist-native\release-v9" rmdir /s /q "dist-native\release-v9" >nul 2>nul
if exist "dist-native\release-v10" rmdir /s /q "dist-native\release-v10" >nul 2>nul
echo.
echo Windows Setup installer: dist-native\ScheduleDesk-Setup-v%APP_VERSION%.exe
echo Single-file portable exe: dist-native\ScheduleDesk.exe
echo Directory release app: dist-native\release-scheduledesk\ScheduleDesk.exe
if not defined NO_PAUSE pause
exit /b 0

:failed
echo.
echo Build failed. Review the error above.
if not defined NO_PAUSE pause
exit /b 1
