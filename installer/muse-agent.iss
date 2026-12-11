; Inno Setup script. Build on Windows after PyInstaller:
;   ISCC.exe installer\muse-agent.iss
; Installs per-user (no admin), registers a logon scheduled task.
#define MyAppName "muse-agent"
#define MyAppVersion "0.6.0"
#define MyAppExeName "muse-agent.exe"

[Setup]
AppId={{8F3B2C41-6D2A-4E57-9A1B-MUSEAGENT001}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=muse-agent-{#MyAppVersion}-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName={#MyAppName}

[Files]
Source: "..\dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\config.example.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "install-task.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "uninstall-task.ps1"; DestDir: "{app}"; Flags: ignoreversion
; Keep an existing config/token on upgrade; only create config on first install.
Source: "..\config.example.json"; DestDir: "{app}"; DestName: "config.json"; Flags: onlyifdoesntexist

[Run]
Filename: "powershell.exe"; Parameters: "-ExecutionPolicy Bypass -File ""{app}\install-task.ps1"" -InstallDir ""{app}"""; Flags: runhidden waituntilterminated
Filename: "schtasks.exe"; Parameters: "/run /tn muse-agent"; Flags: runhidden nowait

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-ExecutionPolicy Bypass -File ""{app}\uninstall-task.ps1"""; Flags: runhidden waituntilterminated; RunOnceId: "RemoveTask"

[UninstallDelete]
; Program files are removed by Inno Setup. Config, token, logs and tasks
; under {app} are intentionally kept so reinstalling preserves identity;
; delete the folder manually for a full wipe.
