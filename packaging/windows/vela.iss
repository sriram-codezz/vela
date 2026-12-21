; Vela Windows Installer — Inno Setup 6 script
;
; Hard Rule #7: Per-user installation with ZERO administrator rights required
; (`PrivilegesRequired=lowest`, `{autopf}` resolves to `%LOCALAPPDATA%\Programs`).
;
; In-place upgrade safety:
; - Fixed AppId ensures future versions upgrade cleanly over existing installs.
; - PrepareToInstall stops running `vela.exe` / `vela-service.exe` cleanly and
;   [InstallDelete] purges stale `_internal` binaries from previous builds while
;   preserving user data in `%APPDATA%\vela` and `%LOCALAPPDATA%\vela\models`.
;
; Build small online installer (downloads ONNX models via First-Run Setup Wizard):
;   iscc packaging\windows\vela.iss
;
; Build offline-full installer (bundles pre-downloaded ONNX models, Decision Q20):
;   iscc /DOFFLINE_FULL /DModelsSourceDir="%LOCALAPPDATA%\vela\models" packaging\windows\vela.iss

#ifndef MyAppVersion
  #define MyAppVersion "0.1.0"
#endif

#define MyAppName "Vela"
#define MyAppPublisher "Vela Contributors"
#define MyAppURL "https://github.com/sriram-codezz/vela"
#define MyAppExeName "vela.exe"
#define MyServiceExeName "vela-service.exe"

#ifndef DistDir
  #define DistDir "..\..\dist\vela"
#endif

#ifndef ModelsSourceDir
  #define ModelsSourceDir "..\..\models"
#endif

[Setup]
AppId={{8C9E5A3B-4D1F-4B7E-9A2D-7F6E3C1B5A04}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
VersionInfoVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
; Hard Rule #7: Never request UAC elevation or administrator privileges.
PrivilegesRequired=lowest
; With PrivilegesRequired=lowest, {autopf} resolves to {localappdata}\Programs.
DefaultDirName={autopf}\Vela
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
LicenseFile=..\..\LICENSE
SetupIconFile=..\assets\vela-icon.ico
OutputDir=..\..\dist
#ifdef OFFLINE_FULL
OutputBaseFilename=Vela-{#MyAppVersion}-offline-full-Setup
; Enable DiskSpanning=yes if bundling a >2 GB local LLM alongside speech ONNX models.
Compression=lzma2/fast
#else
OutputBaseFilename=Vela-{#MyAppVersion}-Setup
Compression=lzma2/ultra64
#endif
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}
CloseApplications=force
CloseApplicationsFilter=*.exe
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "autostart"; Description: "Start Vela at Windows login"; GroupDescription: "Startup:"

[InstallDelete]
; Remove stale PyInstaller runtime files from previous versions on in-place upgrade
; without ever touching user settings (%APPDATA%\vela) or models (%LOCALAPPDATA%\vela\models).
Type: filesandordirs; Name: "{app}\_internal"

[Files]
; Frozen PyInstaller bundle (`vela.exe`, `vela-service.exe`, ONNX runtime libs, PySide6, config & lang packs).
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\assets\vela-icon.png"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "..\assets\vela-icon.svg"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "..\assets\vela-icon.ico"; DestDir: "{app}\assets"; Flags: ignoreversion
#ifdef OFFLINE_FULL
; Decision Q20: Offline-full installer bundles pre-downloaded ONNX models into %LOCALAPPDATA%\vela\models.
Source: "{#ModelsSourceDir}\*"; DestDir: "{localappdata}\vela\models"; Flags: ignoreversion recursesubdirs createallsubdirs
#endif

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Parameters: "start"; IconFilename: "{app}\assets\vela-icon.ico"; Comment: "Offline-first Tamil and English voice assistant"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Parameters: "start"; IconFilename: "{app}\assets\vela-icon.ico"; Tasks: desktopicon; Comment: "Offline-first Tamil and English voice assistant"

[Registry]
; Enabled-by-default per-user login startup (no admin rights required).
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Vela"; ValueData: """{app}\{#MyAppExeName}"" start --tray"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\{#MyAppExeName}"; Parameters: "start"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\{#MyAppExeName}"; Parameters: "start"; Flags: nowait; Check: WizardSilent

[Code]
procedure StopRunningVela();
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/IM {#MyAppExeName} /T /F', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/IM {#MyServiceExeName} /T /F', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopRunningVela();
  Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  StopRunningVela();
  Result := True;
end;
