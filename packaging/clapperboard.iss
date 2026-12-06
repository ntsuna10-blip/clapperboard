#define AppVer "3.2.0"
[Setup]
AppId={{6F1C2B7E-3A54-4C1E-9B2D-C1A9B0A3F301}
AppName=拍板 Clapperboard
AppVersion={#AppVer}
AppVerName=拍板 Clapperboard {#AppVer}
AppPublisher=林宏達
AppPublisherURL=https://github.com/ntsuna10-blip/clapperboard
AppCopyright=Copyright (C) 2026 林宏達 — GPL-3.0-only
DefaultDirName={localappdata}\Programs\Clapperboard
DefaultGroupName=拍板 Clapperboard
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=stage\LICENSE
OutputDir=out
OutputBaseFilename=Clapperboard-{#AppVer}-Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName=拍板 Clapperboard {#AppVer}
VersionInfoVersion={#AppVer}.0

[Languages]
Name: "tchinese"; MessagesFile: "ChineseTraditional.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "ffmpeg"; Description: "下載 FFmpeg（必要，約 100 MB，安裝時由你自行從 BtbN/FFmpeg-Builds 取得）"; Check: not FFmpegPresent
Name: "desktopicon"; Description: "建立桌面捷徑"; Flags: unchecked

[InstallDelete]
Type: filesandordirs; Name: "{app}\clapperboard"
Type: filesandordirs; Name: "{app}\python"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\clapperboard"
Type: filesandordirs; Name: "{app}\python"

[Files]
Source: "stage\*"; DestDir: "{app}"; Excludes: "knowledge\INDEX.md,config\tools.json"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "stage\config\tools.json"; DestDir: "{app}\config"; Flags: ignoreversion
Source: "stage\knowledge\INDEX.md"; DestDir: "{app}\knowledge"; Flags: onlyifdoesntexist uninsneveruninstall

[Icons]
Name: "{group}\拍板 Studio"; Filename: "{app}\clapperboard.cmd"; Parameters: "studio"; WorkingDir: "{app}"
Name: "{group}\拍板命令列"; Filename: "{cmd}"; Parameters: "/k ""{app}\shell.cmd"""; WorkingDir: "{%USERPROFILE}"
Name: "{group}\拍板環境檢查"; Filename: "{cmd}"; Parameters: "/k ""{app}\clapperboard.cmd"" doctor"; WorkingDir: "{app}"
Name: "{group}\說明與授權"; Filename: "{app}\README.md"
Name: "{group}\解除安裝拍板"; Filename: "{uninstallexe}"
Name: "{autodesktop}\拍板 Studio"; Filename: "{app}\clapperboard.cmd"; Parameters: "studio"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\tools\get-ffmpeg.ps1"" -Dest ""{app}\runtime\ffmpeg"""; StatusMsg: "正在下載 FFmpeg…"; Flags: runhidden waituntilterminated; Tasks: ffmpeg
Filename: "{cmd}"; Parameters: "/k ""{app}\clapperboard.cmd"" doctor"; Description: "執行環境檢查"; Flags: postinstall nowait skipifsilent unchecked

[Code]
function FFmpegPresent: Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\runtime\ffmpeg\bin\ffmpeg.exe'));
end;
