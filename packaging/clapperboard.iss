#define AppVer "3.2.4"
#if !FileExists("stage\python\analysis\numpy\__init__.py") || !FileExists("stage\python\analysis\PIL\__init__.py")
  #error Stage the pinned image-analysis wheels as described in packaging/README.md before building Setup.
#endif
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
Name: "{group}\拍板 Studio"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m clapperboard studio --open --port 0"; WorkingDir: "{app}"
Name: "{group}\拍板命令列"; Filename: "{cmd}"; Parameters: "/k ""{app}\shell.cmd"""; WorkingDir: "{%USERPROFILE}"
Name: "{group}\拍板環境檢查"; Filename: "{cmd}"; Parameters: "/k ""{app}\clapperboard.cmd"" doctor"; WorkingDir: "{app}"
Name: "{group}\說明與授權"; Filename: "{app}\README.md"
Name: "{group}\解除安裝拍板"; Filename: "{uninstallexe}"
Name: "{autodesktop}\拍板 Studio"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m clapperboard studio --open --port 0"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\python\python.exe"; Parameters: "-m clapperboard ffmpeg install"; WorkingDir: "{app}"; StatusMsg: "正在下載 FFmpeg…"; Flags: runhidden waituntilterminated; Tasks: ffmpeg
Filename: "{cmd}"; Parameters: "/k ""{app}\clapperboard.cmd"" doctor"; Description: "執行環境檢查"; Flags: postinstall nowait skipifsilent unchecked
Filename: "{app}\python\pythonw.exe"; Parameters: "-m clapperboard studio --open --port 0"; WorkingDir: "{app}"; Description: "立即開啟拍板 Studio"; Flags: postinstall nowait skipifsilent

[Code]
var
  ModelsPage: TInputDirWizardPage;

procedure InitializeWizard;
begin
  ModelsPage := CreateInputDirPage(wpSelectDir, '模型資料夾',
    '沿用已有的模型權重，或選擇日後存放的位置。',
    '留空會保留現有設定。你也可以稍後在 Studio 修改。', False, '');
  ModelsPage.Add('模型資料夾');
end;

function DetectModelFolder(InstallDir: String): String;
var
  Staging, ProbeOutput: String;
  Detected: TArrayOfString;
  ExitCode: Integer;
begin
  Result := '';
  Staging := ExpandConstant('{tmp}\') + '{app}\';
  ProbeOutput := ExpandConstant('{tmp}\model-folder.txt');
  try
    if not FileExists(Staging + 'python\python.exe') then begin
      ExtractTemporaryFiles('{app}\python\*');
      ExtractTemporaryFiles('{app}\clapperboard\comfy_locate.py');
      ExtractTemporaryFiles('{app}\clapperboard\tool_paths.py');
    end;
    if Exec(Staging + 'python\python.exe',
      '-B -m clapperboard.comfy_locate models-folder --root "' + InstallDir +
      '" --output "' + ProbeOutput + '"', Staging, SW_HIDE, ewWaitUntilTerminated, ExitCode) and (ExitCode = 0) then
      if LoadStringsFromFile(ProbeOutput, Detected) and (GetArrayLength(Detected) > 0) then
        Result := Detected[0];
  except
    Log('Could not probe the default model folder; the user can choose a folder or retain installed settings.');
  end;
  if (Result = '') and not FileExists(InstallDir + '\config\tools.local.json') then
    Result := InstallDir + '\models';
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = ModelsPage.ID) and (ModelsPage.Values[0] = '') then
    ModelsPage.Values[0] := DetectModelFolder(WizardDirValue);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ExitCode: Integer;
  Folder: String;
begin
  if CurStep <> ssPostInstall then Exit;
  Folder := Trim(ModelsPage.Values[0]);
  if Folder = '' then Exit;
  if Pos('"', Folder) <> 0 then begin
    SuppressibleMsgBox('模型資料夾名稱不可含雙引號。請在 Studio 重新設定。', mbError, MB_OK, IDOK);
    Exit;
  end;
  if Folder[Length(Folder)] = '\' then Folder := Folder + '\';
  if not Exec(ExpandConstant('{app}\python\python.exe'),
    '-m clapperboard dependencies set-models "' + Folder + '"',
    ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ExitCode) or (ExitCode <> 0) then
    SuppressibleMsgBox('無法儲存模型資料夾。安裝完成後可在 Studio 的「引擎與模型」重新設定。',
      mbError, MB_OK, IDOK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Msg: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    Msg := '拍板已解除安裝。作品、模型與本機設定保留在：' + #13#10 + ExpandConstant('{app}') + #13#10 +
      '（runs、models、runtime、config\tools.local.json 為使用者資料，不會被刪除。）' + #13#10 +
      '確定不再使用時可直接刪除該資料夾。';
    SuppressibleMsgBox(Msg, mbInformation, MB_OK, IDOK);
  end;
end;

function FFmpegPresent: Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\runtime\ffmpeg\bin\ffmpeg.exe'));
end;
