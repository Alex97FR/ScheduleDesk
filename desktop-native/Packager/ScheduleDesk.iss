; Standard Windows Setup script for ScheduleDesk (Inno Setup 6).

#ifndef AppVersion
  #define AppVersion "1.0.3"
#endif
#ifndef ReleaseDir
  #define ReleaseDir "..\..\dist-native\release-scheduledesk"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist-native"
#endif
#ifndef OutputName
  #define OutputName "ScheduleDesk-Setup-v" + AppVersion
#endif

[Setup]
AppId={{7E8E5A2A-6C43-4E2A-9D5E-8B53E912C4F1}
AppName=日程台 (ScheduleDesk)
AppVersion={#AppVersion}
AppVerName=日程台 v{#AppVersion}
AppPublisher=ScheduleDesk
AppPublisherURL=https://github.com/Alex97FR/ScheduleDesk
DefaultDirName={autopf}\ScheduleDesk
DefaultGroupName=日程台
AllowNoIcons=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName=日程台 (ScheduleDesk)
VersionInfoProductVersion={#AppVersion}
VersionInfoDescription=ScheduleDesk Windows Setup Installer
UninstallDisplayName=日程台 (ScheduleDesk) v{#AppVersion}
UninstallDisplayIcon={app}\ScheduleDesk.exe
SetupIconFile=..\Assets\ScheduleDesk.ico
OutputDir={#OutputDir}
OutputBaseFilename={#OutputName}
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
ShowLanguageDialog=no

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
CreateDesktopShortcut=创建桌面快捷方式
LaunchAfterInstall=立即启动 日程台 v{#AppVersion}

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopShortcut}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; Clean stale .NET runtime files on upgrade while preserving user data in %LOCALAPPDATA%\ScheduleDesk.
Type: filesandordirs; Name: "{app}\runtime"

[Files]
Source: "{#ReleaseDir}\ScheduleDesk.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#ReleaseDir}\ScheduleDesk-Backend.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#ReleaseDir}\ScheduleDesk.App.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#ReleaseDir}\ScheduleDesk.App.deps.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#ReleaseDir}\ScheduleDesk.App.runtimeconfig.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#ReleaseDir}\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#ReleaseDir}\terminology.example.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#ReleaseDir}\runtime\*"; DestDir: "{app}\runtime"; Excludes: "*.pdb,*.log,*.bak,*.tmp"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\日程台"; Filename: "{app}\ScheduleDesk.exe"
Name: "{group}\卸载日程台"; Filename: "{uninstallexe}"
Name: "{autodesktop}\日程台"; Filename: "{app}\ScheduleDesk.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\ScheduleDesk.exe"; Description: "{cm:LaunchAfterInstall}"; Flags: nowait postinstall skipifsilent
