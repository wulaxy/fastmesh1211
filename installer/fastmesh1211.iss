; Inno Setup script. Build on Windows after PyInstaller:
;   ISCC.exe installer\fastmesh1211.iss
; Installs per-user (no admin), registers a logon scheduled task.
#define MyAppName "FastMesh1211"
#define MyAppVersion "0.7.0"
#define MyAppExeName "fastmesh1211.exe"

[Setup]
AppId={{A44E1405-A73E-537B-85FB-2483DEEBA099}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=fastmesh1211-{#MyAppVersion}-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName={#MyAppName}
SetupIconFile=..\assets\icon.ico

[Files]
Source: "..\dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\config.example.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "install-task.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "uninstall-task.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\assets\icon.ico"; DestDir: "{app}"; Flags: ignoreversion
; Keep an existing config/token on upgrade; only create config on first install.
Source: "..\config.example.json"; DestDir: "{app}"; DestName: "config.json"; Flags: onlyifdoesntexist

[Run]
Filename: "powershell.exe"; Parameters: "-ExecutionPolicy Bypass -File ""{app}\install-task.ps1"" -InstallDir ""{app}"""; Flags: runhidden waituntilterminated
Filename: "schtasks.exe"; Parameters: "/run /tn FastMesh1211"; Flags: runhidden nowait

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-ExecutionPolicy Bypass -File ""{app}\uninstall-task.ps1"""; Flags: runhidden waituntilterminated; RunOnceId: "RemoveTask"

[UninstallDelete]
; Program files are removed by Inno Setup. Config, token, logs and tasks
; under {app} are intentionally kept so reinstalling preserves identity;
; delete the folder manually for a full wipe.
