; Inno Setup script. Build on Windows after PyInstaller:
;   ISCC.exe installer\fastmesh1211.iss
; Installs per-user (no admin) as a normal desktop app: shortcuts,
; optional logon autostart (tray mode), clean uninstall.
#define MyAppName "FastMesh"
#define MyAppVersion "0.11.2"
#define MyAppExeName "FastMesh.exe"

[Setup]
AppId={{A44E1405-A73E-537B-85FB-2483DEEBA099}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=FastMesh-{#MyAppVersion}-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
SetupIconFile=..\assets\icon.ico
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式:"
Name: "autostart"; Description: "开机自启（登录后进入托盘并启动后台服务）"; GroupDescription: "启动:"

[Files]
; Onedir build: exe + _internal/ runtime folder. Upgrading over an
; old onefile install just adds _internal/ next to the same exe
; path; uninstall removes both (config/data kept unless the user
; answers yes to the data-deletion prompt).
Source: "..\dist\FastMesh\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Root stays clean: exe + _internal/ + data/ + exchange/ +
; docs/ + assets/ + scripts/ (+ uninstaller). Runtime state
; lives in data/, exchange beside the exe.
Source: "..\docs\config.example.json"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "install-task.ps1"; DestDir: "{app}\scripts"; Flags: ignoreversion
Source: "uninstall-task.ps1"; DestDir: "{app}\scripts"; Flags: ignoreversion
Source: "..\assets\icon.ico"; DestDir: "{app}\assets"; Flags: ignoreversion
; Keep an existing config on upgrade; only create on first install.
; Legacy root config.json is migrated into data/ on first start.
Source: "..\docs\config.example.json"; DestDir: "{app}\data"; DestName: "config.json"; Flags: onlyifdoesntexist createallsubdirs

[InstallDelete]
; Pre-0.11.2 loose root copies, now tucked into subfolders.
Type: files; Name: "{app}\README.md"
Type: files; Name: "{app}\LICENSE"
Type: files; Name: "{app}\icon.ico"
Type: files; Name: "{app}\config.example.json"
Type: files; Name: "{app}\install-task.ps1"
Type: files; Name: "{app}\uninstall-task.ps1"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\assets\icon.ico"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\assets\icon.ico"; Tasks: desktopicon

[Run]
Filename: "powershell.exe"; Parameters: "-ExecutionPolicy Bypass -File ""{app}\scripts\install-task.ps1"" -InstallDir ""{app}"""; Flags: runhidden waituntilterminated; Tasks: autostart
Filename: "{app}\{#MyAppExeName}"; Parameters: "--tray"; Description: "启动 {#MyAppName}（托盘运行）"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Stops the service + shell, removes the scheduled task.
Filename: "powershell.exe"; Parameters: "-ExecutionPolicy Bypass -File ""{app}\scripts\uninstall-task.ps1"""; Flags: runhidden waituntilterminated; RunOnceId: "RemoveTask"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Answer: Integer;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    Answer := MsgBox('是否同时删除配置、身份与绑定、日志等数据？' + #13#10 +
      '选“否”将保留数据，重装后原来的设备绑定继续可用。',
      mbConfirmation, MB_YESNO);
    if Answer = IDYES then
    begin
      DelTree(ExpandConstant('{app}'), True, True, True);
      DelTree(ExpandConstant('{localappdata}\FastMesh1211'), True, True, True);
    end;
  end;
end;
