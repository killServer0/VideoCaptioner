; VideoCaptioner desktop installer (Inno Setup 6).
;
; Packages the PyInstaller onedir build (dist\VideoCaptioner) into ONE file:
;   VideoCaptioner-Setup-win64-<AppVersion>.exe
; Per-user install into %LOCALAPPDATA%\Programs\VideoCaptioner (no admin/UAC).
; Desktop shortcut points to the windowed GUI (VideoCaptioner.exe, no console).
; The CLI (videocaptioner-cli.exe) is installed in the same folder but is not
; placed on the desktop.
;
; r14: Simplified-Chinese-first wizard (official Inno ChineseSimplified.isl, vendored under
; scripts/installer_assets), branded wizard side/small images, custom copy for the welcome /
; dir / tasks / ready / finished pages.  The install folder gets UNINSTALL.exe (tiny launcher
; that starts Inno's unins000.exe next to it).
; Uninstalling stops a running app (after confirmation), asks whether to also remove user data
; (settings/models/cache/logs) — default keeps data — and removes program files, shortcuts
; and the registry uninstall entry. 用户数据默认保留（可选择一并清除）。
;
; Build with scripts/build_installer.py (passes the /D defines below).

#ifndef AppVersion
  #define AppVersion "0.0.0-dev"
#endif
#ifndef AppVersionNumeric
  #define AppVersionNumeric "0.0.0.0"
#endif
#ifndef AppDir
  #define AppDir "..\dist\VideoCaptioner"
#endif
#ifndef OutputDir
  #define OutputDir "..\artifacts"
#endif
#ifndef AppSourceDir
  #define AppSourceDir AddBackslash(SourcePath) + ".."
#endif
#ifndef AppSizeMB
  #define AppSizeMB 700
#endif

[Setup]
; Stable AppId so upgrades replace the previous install in place.
AppId={{7B1E4C1A-6D0E-4B8B-9E3C-5F0A2D9C4E61}
AppName=旧日字幕助手 VideoCaptioner
AppVersion={#AppVersion}
AppVerName=旧日字幕助手 VideoCaptioner {#AppVersion}
AppPublisher=旧日字幕助手（killServer0 fork，基于 Weifeng2333 原版）
AppPublisherURL=https://github.com/killServer0/VideoCaptioner
AppSupportURL=https://github.com/killServer0/VideoCaptioner
AppUpdatesURL=https://github.com/killServer0/VideoCaptioner/releases
VersionInfoVersion={#AppVersionNumeric}
VersionInfoProductVersion={#AppVersionNumeric}
VersionInfoDescription=旧日字幕助手 VideoCaptioner {#AppVersion} 安装程序
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={localappdata}\Programs\VideoCaptioner
DefaultGroupName=VideoCaptioner
DisableProgramGroupPage=yes
DisableDirPage=no
UsePreviousAppDir=yes
DirExistsWarning=auto
AllowNoIcons=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
; ---- output: single self-extracting Setup EXE ----
OutputDir={#OutputDir}
OutputBaseFilename=VideoCaptioner-Setup-win64-{#AppVersion}
; lzma2/max + solid keeps Setup.exe compact; ultra64 hit an Inno 6.7.3
; "Out of memory" failure while compressing the bundled 195 MB ffmpeg binaries.
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
SetupLogging=yes
; r14: 品牌化向导图（由 scripts/make_installer_assets.py 生成，产物已随仓库提交到 scripts/installer_assets）
WizardImageFile={#SourcePath}\installer_assets\wizard_side.bmp
WizardSmallImageFile={#SourcePath}\installer_assets\wizard_small.bmp
WizardImageStretch=no
WizardImageAlphaFormat=none
SetupIconFile={#SourcePath}\installer_assets\UNINSTALL.ico
; ---- upgrade / running-app handling ----
; r12: 不再让 RestartManager 自动关闭旧版本（CloseApplications=no）。
; 旧版本（含 r11 及更早，它们不创建任何命名互斥量）是否在运行由 [Code] 里的
; PrepareToInstall + tasklist 检测：运行中会弹窗请用户手动退出后重试，绝不代杀进程。
; 旧版本检测/原位覆盖依赖上面的稳定 AppId + UsePreviousAppDir=yes。
CloseApplications=no
RestartApplications=no
AllowUNCPath=no
; No code signing (unsigned build); SmartScreen may warn on first run.
UninstallDisplayName=旧日字幕助手 VideoCaptioner {#AppVersion}
UninstallDisplayIcon={app}\VideoCaptioner.exe
; r14: 卸载向导弹窗图标与向导图沿用 Setup 的品牌资源
UninstallStyle=modern
Uninstallable=yes
; Data written by the app lives in %LOCALAPPDATA%\VideoCaptioner; the
; uninstaller must not delete anything outside {app}.
[Languages]
; r14: 简体中文为主语言（官方中文翻译，已 vendor 到 scripts/installer_assets/ChineseSimplified.isl）
Name: "chinesesimplified"; MessagesFile: "{#SourcePath}\installer_assets\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

; r14: 界面文案（只对简体中文生效；english 使用 Inno 默认英文文案）
[Messages]
chinesesimplified.WelcomeLabel1=欢迎安装 [name] 安装向导
chinesesimplified.WelcomeLabel2=即将在您的计算机上安装 [name/ver]。[name] 是开源的本地语音转录、字幕翻译与字幕视频合成工具，内置 ffmpeg，开箱即用。%n%n安装不需要管理员权限，只写入当前用户目录，不会改动系统目录。%n%n建议您在继续前关闭其他正在运行的应用程序。
chinesesimplified.WizardSelectDir=选择安装位置
chinesesimplified.SelectDirDesc=要把 旧日字幕助手 VideoCaptioner 安装到哪里？
chinesesimplified.SelectDirTitle=选择安装位置
chinesesimplified.SelectDirLabel3=安装程序将把 旧日字幕助手 VideoCaptioner 安装到下面的文件夹。%n%n默认位置不需要管理员权限；如果 C 盘空间紧张，可以改到其它磁盘（安装完成后请不要手动移动安装目录）。
chinesesimplified.SelectDirBrowseLabel=点击“下一步”继续；要安装到其它位置，请点击“浏览”。
chinesesimplified.WizardSelectTasks=选择附加任务
chinesesimplified.SelectTasksDesc=安装时还需要做哪些附加设置？
chinesesimplified.SelectTasksLabel2=选择安装 旧日字幕助手 VideoCaptioner 时要执行的附加任务，然后点击“下一步”。%n%n开始菜单快捷方式、卸载入口（安装目录下的 UNINSTALL.exe）与命令行工具会始终安装。
chinesesimplified.TasksDesc=附加任务
chinesesimplified.WizardReady=准备安装
chinesesimplified.ReadyLabel1=安装程序已备好，现在可以把 旧日字幕助手 VideoCaptioner 安装到您的计算机。
chinesesimplified.ReadyLabel2a=点击“安装”开始安装；如需修改任何设置，请点击“上一步”。
chinesesimplified.ReadyLabel2b=点击“安装”开始安装。
chinesesimplified.WizardInstalling=正在安装
chinesesimplified.InstallingLabel=正在把 旧日字幕助手 VideoCaptioner 安装到您的计算机，请稍候……
chinesesimplified.ClickNext=点击“下一步”继续，或点击“取消”退出安装。
chinesesimplified.FinishedHeadingLabel=旧日字幕助手 VideoCaptioner 安装完成
chinesesimplified.FinishedLabel=旧日字幕助手 VideoCaptioner 已安装到您的计算机。%n%n· 桌面与开始菜单的「VideoCaptioner」启动图形界面%n· 命令行工具 videocaptioner-cli.exe 位于安装目录，可在终端中直接运行%n· 需要卸载时，运行安装目录下的 UNINSTALL.exe（或开始菜单里的「卸载 VideoCaptioner」）
chinesesimplified.ClickFinish=点击“完成”退出安装程序。
chinesesimplified.ConfirmUninstall=确定要卸载 旧日字幕助手 VideoCaptioner 吗？%n%n卸载会移除安装目录下的程序文件、开始菜单与桌面快捷方式以及系统“已安装的应用”中的登记项。%n%n接下来会询问您如何处理用户数据（设置、模型与缓存）。
chinesesimplified.UninstallStatusLabel=正在从您的计算机中移除 旧日字幕助手 VideoCaptioner，请稍候……
chinesesimplified.StatusUninstalling=正在卸载 旧日字幕助手 VideoCaptioner...
chinesesimplified.UninstallAppFullTitle=卸载 旧日字幕助手 VideoCaptioner

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式（VideoCaptioner 图形界面）"; GroupDescription: "附加任务："; Flags: checkedonce

[Files]
; Entire onedir bundle: VideoCaptioner.exe (GUI), videocaptioner-cli.exe, _internal\...
Source: "{#AppDir}\*"; DestDir: "{app}"; Excludes: "*.log"; Flags: ignoreversion recursesubdirs createallsubdirs
; r12: helper used only after the user confirms "stop running app". dontcopy = embedded in the
; Setup EXE only; extracted to {tmp} on demand by ExtractTemporaryFile in RunStopHelper
; (PrepareToInstall runs before normal [Files] install, so deleteafterinstall would be too late).
; r14: 卸载器也要先停止运行中的程序；卸载阶段不能用 ExtractTemporaryFile，所以随安装目录带一份停进程脚本
Source: "{#SourcePath}\installer_stop_app.ps1"; DestDir: "{app}\_internal\_uninst"; Flags: ignoreversion
Source: "{#SourcePath}\installer_stop_app.ps1"; DestDir: "{tmp}"; Flags: dontcopy
; r14: 一键卸载入口（构建产物已提交；源码 scripts/uninstall_launcher/UNINSTALL.cs，由 build_installer.py 重新编译）
Source: "{#SourcePath}\installer_assets\UNINSTALL.exe"; DestDir: "{app}"; Flags: ignoreversion
; r14: 卸载时“一并清除用户数据”的可选清理脚本（纯 ASCII；只在卸载器里由用户选择「是」/静默 /PURGEDATA 时运行）
Source: "{#SourcePath}\uninstall_purge.ps1"; DestDir: "{app}\_internal\_uninst"; Flags: ignoreversion

[Icons]
; Desktop + Start menu shortcuts point ONLY to the windowed GUI executable.
; r12: IMPORTANT — Inno treats a backslash inside an icon Name after "{group}\"
; as a subdirectory separator. Never put "/" or "\" in the caption part
; (old r1-r11 names like "{group}\卸载 VideoCaptioner / Uninstall VideoCaptioner"
; tried to save into "...\卸载 VideoCaptioner \ Uninstall VideoCaptioner.lnk"
; -> IPersistFile::Save failed; code 0x80070003).  Keep captions separator-free;
; if a bilingual label is needed use brackets like "卸载 VideoCaptioner (Uninstall)".
Name: "{autodesktop}\VideoCaptioner"; Filename: "{app}\VideoCaptioner.exe"; WorkingDir: "{app}"; Comment: "VideoCaptioner 旧日字幕助手（图形界面，无控制台窗口）"; Tasks: desktopicon
Name: "{group}\VideoCaptioner"; Filename: "{app}\VideoCaptioner.exe"; WorkingDir: "{app}"; Comment: "VideoCaptioner 旧日字幕助手（图形界面）"
Name: "{group}\卸载 VideoCaptioner (Uninstall)"; Filename: "{app}\UNINSTALL.exe"; WorkingDir: "{app}"; Comment: "一键卸载 VideoCaptioner（会先确认，并可选择是否保留用户数据）"
Name: "{group}\VideoCaptioner 命令行帮助 (CLI help)"; Filename: "{app}\videocaptioner-cli.exe"; Parameters: "--help"; WorkingDir: "{app}"; Comment: "查看 videocaptioner-cli 帮助"; Flags: runminimized

[Run]
Filename: "{app}\VideoCaptioner.exe"; Description: "立即启动 旧日字幕助手 VideoCaptioner"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent

[Registry]
; r16: 自有的「上次安装位置」标记（独立于 Inno 的卸载项）。卸载时随 uninsdeletekey 清除。
; 作用：即使 Inno 的卸载注册项被清理/损坏，下一次安装仍能识别旧版本并原位覆盖。
Root: HKCU; Subkey: "Software\OldDayVideoCaptioner"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\OldDayVideoCaptioner"; ValueType: string; ValueName: "Version"; ValueData: "{#AppVersion}"

[UninstallRun]
; (r14) The purge helper runs from [Code] CurUninstallStepChanged after the user chooses to remove
; user data; only files installed under {app} plus the in-app launcher copy are handled by Inno.

[Code]
function GetFreeSpaceMB(const Dir: String): Int64;
var
  Root: String;
  FreeBytes, TotalBytes: Int64;
begin
  Root := ExtractFileDrive(Dir) + '\';
  if GetSpaceOnDisk64(Root, FreeBytes, TotalBytes) then
    Result := FreeBytes div (1024 * 1024)
  else
    Result := -1;
end;

// Refuse to install if the target drive cannot hold the extracted bundle
// (required = extracted size * 1.2 + 50 MB headroom).
function NextButtonClick(CurPageID: Integer): Boolean;
var
  NeededMB, FreeMB: Int64;
  TargetDir: String;
begin
  Result := True;
  if CurPageID = wpSelectDir then
  begin
    TargetDir := WizardDirValue;
    NeededMB := Int64({#AppSizeMB}) * 12 div 10 + 50;
    FreeMB := GetFreeSpaceMB(TargetDir);
    if (FreeMB >= 0) and (FreeMB < NeededMB) then
    begin
      MsgBox('目标磁盘空间不足：' + #13#10 +
             '安装 VideoCaptioner 需要至少 ' + IntToStr(NeededMB) + ' MB 可用空间，' + #13#10 +
             '当前 ' + ExtractFileDrive(TargetDir) + ' 盘仅有 ' + IntToStr(FreeMB) + ' MB。' + #13#10 +
             '请清理磁盘或选择其他安装位置后重试。',
             mbError, MB_OK);
      Result := False;
    end;
  end;
end;

// ---------------------------------------------------------------------------
// r12: 旧版本检测 + 运行中检测 + 原位覆盖升级
// ---------------------------------------------------------------------------

// 旧版注册的卸载信息（Inno 固定使用 <稳定的 AppId>_is1）。存在即说明本机装过 VideoCaptioner。
function FindPreviousInstall(out PrevVersion: String): Boolean;
var
  Key: String;
begin
  Result := False;
  PrevVersion := '';
  Key := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{7B1E4C1A-6D0E-4B8B-9E3C-5F0A2D9C4E61}_is1';
  if RegQueryStringValue(HKCU, Key, 'DisplayVersion', PrevVersion) or
     RegQueryStringValue(HKLM, Key, 'DisplayVersion', PrevVersion) or
     RegQueryStringValue(HKLM32, Key, 'DisplayVersion', PrevVersion) then
    Result := True
  else
    PrevVersion := '';
end;

// ---------------------------------------------------------------------------
// r16：更可靠的「已安装旧版本」检测（供 UpdateReadyMemo / InitializeSetup / PrepareToInstall 用）
//
// 第 1 步 FindPreviousInstall —— Inno 自己的卸载注册项（最权威，含版本号）。
// 第 2 步 FindPreviousInstallAnywhere —— 没找到注册项时，扫描常见安装位置：
//     a) 本软件自有的 HKCU\Software\OldDayVideoCaptioner\InstallDir（r16 起写入，卸载时清除）；
//     b) Inno 卸载键里所有 DisplayName 含 "VideoCaptioner" 的项（旧品牌名 / 历史 AppId）；
//     c) 默认安装目录 %LOCALAPPDATA%\Programs\VideoCaptioner、旧默认目录及 %LOCALAPPDATA% /
//        %ProgramFiles% 下的残留 VideoCaptioner.exe（含 r1~r13 老版本，它们虽无版本号也算旧版本）。
//  返回 True 时 PrevDir 为旧版本安装目录（可能为空串），PrevVersion 为版本号或空串。
//   版本号来源：卸载项 DisplayVersion → 安装目录 _internal\resource\version.txt →
//   安装目录 _internal\_internal\resource\version.txt（极老布局）→ VideoCaptioner.exe 的 FileVersion。
// ---------------------------------------------------------------------------

function ReadVersionMarker(const AppDir: String): String;
var
  Lines: TArrayOfString;
  Candidate: String;
begin
  Result := '';
  if AppDir = '' then exit;
  Candidate := AddBackslash(AppDir) + '_internal\resource\version.txt';
  if LoadStringsFromFile(Candidate, Lines) then
    if GetArrayLength(Lines) > 0 then
    begin
      Result := Trim(Lines[0]);
      exit;
    end;
  Candidate := AddBackslash(AppDir) + '_internal\_internal\resource\version.txt';
  if LoadStringsFromFile(Candidate, Lines) then
    if GetArrayLength(Lines) > 0 then
    begin
      Result := Trim(Lines[0]);
      exit;
    end;
end;

function DirHasPreviousInstall(const AppDir: String): Boolean;
begin
  Result := (AppDir <> '') and
            (FileExists(AddBackslash(AppDir) + 'VideoCaptioner.exe') or
             FileExists(AddBackslash(AppDir) + 'videocaptioner.exe') or
             FileExists(AddBackslash(AppDir) + 'unins000.exe'));
end;

// 读取 exe 的 FileVersion（r16+ 构建由 PyInstaller 版本资源写入）；失败返回 ''。
function ReadExeFileVersion(const ExePath: String): String;
var
  Ver: String;
begin
  Result := '';
  if not FileExists(ExePath) then exit;
  try
    if GetVersionNumbersString(ExePath, Ver) then
    begin
      Result := Ver;
    end;
  except
    Result := '';
  end;
end;

// 在某个注册表根键的 Uninstall 下查找 DisplayName 含 VideoCaptioner 的卸载项（r16）。
function ScanUninstallRoot(Root: Integer; out Dir, Version: String): Boolean;
var
  I: Integer;
  Names: TArrayOfString;
  SubKey, Base, DisplayName, DispVer, InstallLoc: String;
begin
  Result := False;
  Dir := '';
  Version := '';
  Base := 'Software\Microsoft\Windows\CurrentVersion\Uninstall';
  Names := [];
  if not RegGetSubkeyNames(Root, Base, Names) then exit;
  for I := 0 to GetArrayLength(Names) - 1 do
  begin
    SubKey := Names[I];
    if Pos('videocaptioner', LowerCase(SubKey)) > 0 then
    begin
      DisplayName := '';
      DispVer := '';
      InstallLoc := '';
      RegQueryStringValue(Root, Base + '\' + SubKey, 'DisplayName', DisplayName);
      if Pos('videocaptioner', LowerCase(DisplayName)) > 0 then
      begin
        RegQueryStringValue(Root, Base + '\' + SubKey, 'DisplayVersion', DispVer);
        RegQueryStringValue(Root, Base + '\' + SubKey, 'InstallLocation', InstallLoc);
        Log('ScanUninstallRoot: key=' + SubKey + ' name=' + DisplayName + ' ver=[' + DispVer + '] loc=[' + InstallLoc + ']');
        Dir := Trim(InstallLoc);
        Version := DispVer;
        Result := True;
        exit;
      end;
    end;
  end;
end;

function FindPreviousInstallAnywhere(out PrevDir: String; out PrevVersion: String): Boolean;
var
  Candidate, RegDir: String;
begin
  Result := False;
  PrevDir := '';
  PrevVersion := '';
  // a) 自有标记
  RegDir := '';
  if RegQueryStringValue(HKCU, 'Software\OldDayVideoCaptioner', 'InstallDir', RegDir) then
    if DirHasPreviousInstall(RegDir) then
    begin
      PrevDir := RegDir;
      PrevVersion := ReadVersionMarker(RegDir);
      if PrevVersion = '' then
        PrevVersion := ReadExeFileVersion(AddBackslash(RegDir) + 'VideoCaptioner.exe');
      Log('FindPreviousInstallAnywhere: self marker -> dir=' + PrevDir + ' version=[' + PrevVersion + ']');
      Result := True;
      exit;
    end;
  // b) 枚举卸载键（HKCU / HKLM / HKLM 32 位视图）里名字带 VideoCaptioner 的项
  if ScanUninstallRoot(HKCU, PrevDir, PrevVersion) then
  begin
    Log('FindPreviousInstallAnywhere: uninstall key (HKCU) -> dir=[' + PrevDir + '] ver=[' + PrevVersion + ']');
    Result := True;
    exit;
  end;
  if ScanUninstallRoot(HKLM, PrevDir, PrevVersion) then
  begin
    Log('FindPreviousInstallAnywhere: uninstall key (HKLM) -> dir=[' + PrevDir + '] ver=[' + PrevVersion + ']');
    Result := True;
    exit;
  end;
  if ScanUninstallRoot(HKLM32, PrevDir, PrevVersion) then
  begin
    Log('FindPreviousInstallAnywhere: uninstall key (HKLM32) -> dir=[' + PrevDir + '] ver=[' + PrevVersion + ']');
    Result := True;
    exit;
  end;
  // c) 默认/常见安装目录残留（r1~r13 老版本没有版本标记、也没有可供识别的注册项时）
  Candidate := ExpandConstant('{localappdata}\Programs\VideoCaptioner');
  if DirHasPreviousInstall(Candidate) then
  begin
    PrevDir := Candidate;
    PrevVersion := ReadVersionMarker(Candidate);
    Log('FindPreviousInstallAnywhere: default dir exists -> ' + Candidate + ' version=[' + PrevVersion + ']');
    Result := True;
    exit;
  end;
end;

// 摘要文案用：优先版本号，没有就带上目录。
function PreviousInstallSummary(const PrevDir, PrevVersion: String): String;
begin
  if PrevVersion <> '' then
    Result := 'VideoCaptioner ' + PrevVersion
  else if PrevDir <> '' then
    Result := 'VideoCaptioner（目录：' + PrevDir + '）'
  else
    Result := 'VideoCaptioner（旧版本）';
end;

// r16：把主窗口标题改成「安装 … 覆盖升级」，一眼可见是在升级而不是全新安装。
procedure ShowUpgradeTitle(const PrevDir, PrevVersion: String);
begin
  try
    if PrevVersion <> '' then
      WizardForm.Caption := '安装 旧日字幕助手 VideoCaptioner {#AppVersion} — 覆盖升级（已安装 ' + PrevVersion + '）'
    else
      WizardForm.Caption := '安装 旧日字幕助手 VideoCaptioner {#AppVersion} — 检测到已安装的旧版本，将覆盖安装';
    Log('ShowUpgradeTitle: ' + WizardForm.Caption + ' prevDir=' + PrevDir);
  except
    Log('ShowUpgradeTitle failed (ignored)');
  end;
end;

// r16：启动时（InitializeSetup，在欢迎页之前）检测旧版本；找不到注册项时用多来源检测。
function InitializeSetup(): Boolean;
var
  PrevDir, PrevVersion: String;
begin
  Result := True;
  try
    if FindPreviousInstall(PrevVersion) then
    begin
      PrevDir := '';
      RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{7B1E4C1A-6D0E-4B8B-9E3C-5F0A2D9C4E61}_is1', 'InstallLocation', PrevDir);
      Log('InitializeSetup: previous install (registry) version=' + PrevVersion + ' dir=' + PrevDir);
    end
    else if FindPreviousInstallAnywhere(PrevDir, PrevVersion) then
    begin
      Log('InitializeSetup: previous install (fallback) version=[' + PrevVersion + '] dir=' + PrevDir);
    end
    else
    begin
      Log('InitializeSetup: no previous install detected');
    end;
  except
    Log('InitializeSetup: previous-install detection raised an exception (ignored)');
  end;
end;

// r16：覆盖安装前确认 —— 目标目录已有 VideoCaptioner.exe 时，交互模式下明确告知将原位覆盖
// （保留设置与用户数据），用户可以选择继续或取消；静默模式只写日志不打断。
// 返回 '' 表示继续安装；返回非空字符串表示用户放弃（由 PrepareToInstall 作为中止原因返回）。
function ConfirmOverwriteExistingInPlace: String;
var
  PrevDir, PrevVersion: String;
  Target: String;
  Choice: Integer;
  HaveOld: Boolean;
begin
  Result := '';
  Target := ExpandConstant('{app}');
  if not FileExists(AddBackslash(Target) + 'VideoCaptioner.exe') then exit;
  HaveOld := FindPreviousInstall(PrevVersion);
  PrevDir := '';
  if not HaveOld then
    HaveOld := FindPreviousInstallAnywhere(PrevDir, PrevVersion);
  Log('ConfirmOverwriteExistingInPlace: target=' + Target + ' detected=' + IntToStr(Ord(HaveOld)) +
      ' version=[' + PrevVersion + '] dir=[' + PrevDir + '] silent=' + IntToStr(Ord(WizardSilent)));
  if WizardSilent then exit;
  if HaveOld and (PrevVersion <> '') then
  begin
    Choice := MsgBox('检测到已安装 ' + PreviousInstallSummary(PrevDir, PrevVersion) + '。' + #13#10 + #13#10 +
                     '继续将以新版本 {#AppVersion} 原位覆盖安装到：' + #13#10 + '  ' + Target + #13#10 + #13#10 +
                     '安装目录里的旧程序文件会被替换为新版本；您的设置、模型与缓存（%LOCALAPPDATA%\VideoCaptioner）会保留。' + #13#10 + #13#10 +
                     '  「是」 = 继续覆盖安装（推荐）' + #13#10 +
                     '  「否」 = 暂不安装，退出安装程序',
                     mbConfirmation, MB_YESNO);
    if Choice <> IDYES then
    begin
      Result := '已取消覆盖安装（目标目录已有旧版本，用户选择暂不覆盖）。';
      exit;
    end;
    Log('ConfirmOverwriteExistingInPlace: user confirmed in-place overwrite');
  end;
end;

// r16：进入向导后立即把标题换成覆盖升级提示（欢迎页就能看到）。
procedure InitializeWizard();
var
  PrevDir, PrevVersion: String;
begin
  try
    if FindPreviousInstall(PrevVersion) then
      ShowUpgradeTitle('', PrevVersion)
    else if FindPreviousInstallAnywhere(PrevDir, PrevVersion) then
      ShowUpgradeTitle(PrevDir, PrevVersion);
  except
    Log('InitializeWizard: upgrade title failed (ignored)');
  end;
end;

// 用 tasklist 按镜像名查进程。覆盖旧版（r11 及更早不创建互斥量）+ 新版（GUI/CLI 都会持有应用互斥量）。
function IsImageRunning(const ExeName: String): Boolean;
var
  TempFile, CmdLine: String;
  Lines: TArrayOfString;
  I, ResultCode: Integer;
begin
  Result := False;
  TempFile := ExpandConstant('{tmp}\vc_setup_tasklist.txt');
  CmdLine := '/C tasklist /FI "IMAGENAME eq ' + ExeName + '" /FO CSV /NH > "' + TempFile + '" 2>NUL';
  Exec(ExpandConstant('{cmd}'), CmdLine, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  if LoadStringsFromFile(TempFile, Lines) then
    for I := 0 to GetArrayLength(Lines) - 1 do
      if Pos(LowerCase(ExeName), LowerCase(Lines[I])) > 0 then
        Result := True;
  DeleteFile(TempFile);
end;

// 新版运行时会持有这个会话内互斥量（见 videocaptioner/core/utils/single_instance.py）；
// CheckForMutexes 只查不创建，不会阻止用户继续或影响被测程序。
function IsAppMutexHeld: Boolean;
begin
  Result := CheckForMutexes('Local\OldDayVideoCaptioner.AppRunning')
            or CheckForMutexes('OldDayVideoCaptioner.AppRunning');
end;

function IsAppRunning: Boolean;
begin
  Result := IsImageRunning('VideoCaptioner.exe')
            or IsImageRunning('videocaptioner-cli.exe')
            or IsAppMutexHeld;
end;

// 调用 scripts/installer_stop_app.ps1：先停看门狗、再停 GUI/CLI 任务及其子进程（ffmpeg）。
// 返回 True 表示脚本执行完毕且退出码为 0。
function RunStopHelper(const LogPath: String): Boolean;
var
  PsFile, Params, CmdLine: String;
  ResultCode: Integer;
begin
  Result := False;
  PsFile := ExpandConstant('{tmp}\installer_stop_app.ps1');
  // 从 Setup EXE 内嵌副本解出（Flags: dontcopy）；每次都重新解出，避免临时目录被清后缺失
  ExtractTemporaryFile('installer_stop_app.ps1');
  if not FileExists(PsFile) then
  begin
    Log('RunStopHelper: helper script missing: ' + PsFile);
    exit;
  end;
  Params := '-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + PsFile + '"';
  if LogPath <> '' then
    Params := Params + ' -LogFile "' + LogPath + '"';
  // 优先用系统自带 PowerShell（Win10/11 必有）；不用 pwsh 以免未安装的机器失败
  CmdLine := '/C ""' + ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe') + '" ' + Params + ' >NUL 2>&1"';
  Log('RunStopHelper: running helper');
  // 必须用 {sys}（64 位系统上的 64 位 cmd）：{tmp} 是 64 位进程的临时目录，32 位 cmd 会被重定向到 SysWOW64 的 Temp
  if Exec(ExpandConstant('{sys}\cmd.exe'), CmdLine, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
  begin
    Log('RunStopHelper: helper exit code=' + IntToStr(ResultCode));
    Result := (ResultCode = 0);
  end
  else
    Log('RunStopHelper: failed to launch cmd/powershell');
end;

// 确认后停止旧版本：先尝试自动停止（最多 3 轮），仍有残留则说明用户权限/环境不允许，提示手动处理。
function StopRunningAppWithConsent(const LogPath: String): Boolean;
var
  Attempt: Integer;
begin
  Result := False;
  for Attempt := 1 to 3 do
  begin
    if not IsAppRunning then
    begin
      Result := True;
      exit;
    end;
    if not RunStopHelper(LogPath) then
      Sleep(700); // 让残留进程退出；下一轮再查
  end;
  Result := not IsAppRunning;
end;

// 升级安装前：检查旧版本是否在运行。
//   * 交互模式：提示用户，可选择「停止 VideoCaptioner 并继续安装」（人工确认后才代停）或「取消」；
//     也可先手动退出后点「重试」。
//   * 静默模式（/SILENT、/VERYSILENT）：绝不代杀，直接中止安装并给出错误。
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Attempt, Choice: Integer;
  LogPath, ConfirmResult: String;
begin
  Result := '';
  NeedsRestart := False;
  LogPath := ExpandConstant('{tmp}\vc_stop_app.log');
  for Attempt := 1 to 3 do
  begin
    if not IsAppRunning then
    begin
      Log('PrepareToInstall: no running VideoCaptioner instance (attempt ' + IntToStr(Attempt) + ')');
      // r16：覆盖安装前最后确认一次 —— 如果安装目录里已有旧版本，把「旧版本 → 新版本」写进日志并
      // 在交互模式下用一个可选的短提示告知用户（静默模式只写日志，不打断）。
      // r16：覆盖安装前确认（旧版本 → 新版本原位覆盖，保留用户数据）。返回非空字符串时中止安装。
      ConfirmResult := ConfirmOverwriteExistingInPlace;
      if ConfirmResult <> '' then
      begin
        Result := ConfirmResult;
        Log('PrepareToInstall: user declined in-place overwrite -> aborted');
        exit;
      end;
      exit;
    end;
    Log('PrepareToInstall: VideoCaptioner is running (attempt ' + IntToStr(Attempt) + ')');
    if WizardSilent then
    begin
      Result := 'VideoCaptioner 正在运行，无法覆盖安装。请手动退出所有 VideoCaptioner 窗口或命令行任务后重新运行安装程序。';
      Log('PrepareToInstall: silent mode -> aborting because app is running');
      exit;
    end;
    // 自定义三选一对话框：是=停止并继续安装；否=我手动退出后重试；取消=退出安装
    Choice := MsgBox('检测到 VideoCaptioner 正在运行（可能是旧版本）。' + #13#10 + #13#10 +
                     '继续覆盖安装需要先停止它，否则文件被占用会导致更新失败或旧进程仍在运行。' + #13#10 +
                     '停止操作会结束：VideoCaptioner 窗口、正在运行的命令行任务（包括转录/翻译/合成/下载等）' + #13#10 +
                     '以及它们的崩溃看门狗与 ffmpeg 子进程。未保存的进度会丢失。' + #13#10 + #13#10 +
                     '  「是」  = 停止 VideoCaptioner 并继续安装（推荐）' + #13#10 +
                     '  「否」  = 我已手动退出，重试检测' + #13#10 +
                     '  「取消」= 暂不安装，退出安装程序',
                     mbConfirmation, MB_YESNOCANCEL);
    if Choice = IDCANCEL then
    begin
      Result := '安装已取消：VideoCaptioner 正在运行。请手动退出后重新运行安装程序。';
      Log('PrepareToInstall: user cancelled while app running');
      exit;
    end;
    if Choice = IDYES then
    begin
      Log('PrepareToInstall: user confirmed "stop app and continue" -> running stop helper');
      if StopRunningAppWithConsent(LogPath) then
      begin
        Log('PrepareToInstall: app stopped after user confirmation');
        exit;
      end;
      // 停止失败：不直接报错退出，转入下一轮提示，让用户选择手动退出或取消
      MsgBox('未能自动停止全部 VideoCaptioner 进程（可能权限不足或进程被保护）。' + #13#10 +
             '请手动退出（包括任务管理器中残留的 videocaptioner-cli.exe / ffmpeg），然后点击「重试」。',
             mbError, MB_OK);
      continue;
    end;
    // IDNO: user says they will exit manually -> loop re-checks
    Sleep(500);
  end;
  if IsAppRunning then
  begin
    Result := 'VideoCaptioner 仍在运行，无法覆盖安装。请手动退出后重试。';
  end;
end;

// 清理 r1-r11 安装器留下的坏目录：旧版 [Icons] 的快捷方式名带了 "/"，
// Inno 会把 "/" 前面的部分当成目录，在开始菜单创建出这些空子目录。
procedure CleanLegacyBrokenStartMenuDirs;
var
  GroupDir: String;
begin
  GroupDir := ExpandConstant('{group}');
  if GroupDir = '' then exit;
  // 只删旧版已知的坏目录（里面没有有效快捷方式）；如用户手动放过文件则保留。
  if DirExists(GroupDir + '\卸载 VideoCaptioner') then
    if RemoveDir(GroupDir + '\卸载 VideoCaptioner') then
      Log('CleanLegacy: removed stale dir (uninstall)')
    else
      Log('CleanLegacy: kept non-empty dir (uninstall)');
  if DirExists(GroupDir + '\VideoCaptioner 命令行帮助') then
    if RemoveDir(GroupDir + '\VideoCaptioner 命令行帮助') then
      Log('CleanLegacy: removed stale dir (cli help)')
    else
      Log('CleanLegacy: kept non-empty dir (cli help)');
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    CleanLegacyBrokenStartMenuDirs;
  end;
end;

// Show a short note on the ready page about what gets installed where.
function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo,
  MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: String): String;
var
  PrevVersion, PrevDir: String;
  Found: Boolean;
  UpgradeNote: String;
begin
  UpgradeNote := '';
  Found := FindPreviousInstall(PrevVersion);
  PrevDir := '';
  if not Found then
    Found := FindPreviousInstallAnywhere(PrevDir, PrevVersion);
  if Found then
  begin
    Log('UpdateReadyMemo: previous install detected, version=[' + PrevVersion + '] dir=[' + PrevDir + ']');
    if PrevVersion <> '{#AppVersion}' then
      UpgradeNote := '检测到已安装旧版本：' + PreviousInstallSummary(PrevDir, PrevVersion) + NewLine +
                     '本次将以新版本 {#AppVersion} 原位覆盖升级（保留设置与用户数据）。' + NewLine + NewLine
    else
      UpgradeNote := '检测到已安装相同版本：VideoCaptioner ' + PrevVersion + NewLine +
                     '继续将重新覆盖安装当前版本。' + NewLine + NewLine;
  end
  else if FileExists(ExpandConstant('{app}\VideoCaptioner.exe')) then
  begin
    Log('UpdateReadyMemo: existing VideoCaptioner.exe found in target dir');
    UpgradeNote := '检测到目标目录已有 VideoCaptioner，将以 {#AppVersion} 覆盖安装。' + NewLine + NewLine;
  end
  else
    Log('UpdateReadyMemo: no previous install detected');
  Result := UpgradeNote + MemoDirInfo + NewLine + NewLine +
            '安装内容：VideoCaptioner 图形界面（VideoCaptioner.exe，全程无控制台窗口）' + NewLine +
            '          命令行工具（videocaptioner-cli.exe，仅命令行使用）' + NewLine +
            '          内置 ffmpeg / ffprobe 与字幕样式、字体' + NewLine +
            '用户数据保留在 %LOCALAPPDATA%\VideoCaptioner，升级与卸载都不会删除。' + NewLine + NewLine +
            MemoTasksInfo;
end;

// ===========================================================================
// r14: 卸载流程 —— 停止运行中的程序 → 确认 → 可选清除用户数据 → 清理快捷方式/注册表
// ===========================================================================

// 卸载器里把 {app}\_internal\_uninst 下的脚本解出到 {tmp} 再执行（初始化阶段 {tmp} 变量尚不可用）。
const
  UNINSTALL_PURGE_NAME = 'uninstall_purge.ps1';

function ReadCommandTail: String;
begin
  // 第二阶段（/SECONDPHASE=...）命令行尾部；可用于读取用户传入的 /PURGEDATA 等开关
  Result := GetCmdTail;
end;

function TailHasSwitch(const Tail, SwitchName: String): Boolean;
var
  Upper, Needle1, Needle2: String;
begin
  Upper := UpperCase(Tail);
  Needle1 := UpperCase(SwitchName) + ' ';
  Needle2 := UpperCase(SwitchName) + '"';
  Result := False;
  if Pos(Needle1, Upper) > 0 then
    Result := True;
  if Pos(Needle2, Upper) > 0 then
    Result := True;
end;

// 把内嵌于安装目录 _internal\_uninst\ 的清理脚本解出到 {tmp}\r14_uninst\，返回脚本完整路径（失败返回 ''）。
function EnsurePurgeHelper: String;
var
  SrcDir, TmpDir, DstFile, Marker: String;
  Lines: TArrayOfString;
  I: Integer;
begin
  Result := '';
  SrcDir := ExpandConstant('{app}\_internal\_uninst');
  TmpDir := ExpandConstant('{tmp}\r14_uninst');
  DstFile := TmpDir + '\' + UNINSTALL_PURGE_NAME;
  if not FileExists(SrcDir + '\' + UNINSTALL_PURGE_NAME) then
  begin
    Log('UninstallPurge: helper missing in ' + SrcDir);
    exit;
  end;
  if not DirExists(TmpDir) then
    ForceDirectories(TmpDir);
  // 每次重新复制，保证用的是本次安装自带的版本
  if CopyFile(SrcDir + '\' + UNINSTALL_PURGE_NAME, DstFile, False) then
  begin
    Log('UninstallPurge: helper staged at ' + DstFile);
    Result := DstFile;
  end
  else
    Log('UninstallPurge: failed to copy helper from ' + SrcDir);
end;

// 启动清理脚本（隐藏窗口，同步等待），日志写入 {tmp}\vc_purge.log 并在卸载日志里回报结果。
// 返回 True 表示脚本退出码为 0（用户数据目录已被移除或本来就不存在）。
function RunPurgeHelper(const ScriptFile: String): Boolean;
var
  Params, CmdLine, LogPath: String;
  Lines: TArrayOfString;
  I: Integer;
  ResultCode: Integer;
begin
  Result := False;
  if ScriptFile = '' then
  begin
    Log('RunPurgeHelper: no script');
    exit;
  end;
  LogPath := ExpandConstant('{tmp}\vc_purge.log');
  Params := '-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + ScriptFile + '" -LogFile "' + LogPath + '"';
  CmdLine := '/C ""' + ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe') + '" ' + Params + ' >NUL 2>&1"';
  Log('RunPurgeHelper: running ' + ScriptFile);
  if Exec(ExpandConstant('{sys}\cmd.exe'), CmdLine, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
  begin
    Result := (ResultCode = 0);
    Log('RunPurgeHelper: exit code=' + IntToStr(ResultCode));
  end
  else
    Log('RunPurgeHelper: failed to launch cmd/powershell');
  if FileExists(LogPath) then
  begin
    if LoadStringsFromFile(LogPath, Lines) then
      for I := 0 to GetArrayLength(Lines) - 1 do
        Log('PurgeLog: ' + Lines[I]);
  end;
end;

// 卸载器在剔除自身/清理 {app} 之前需要确保 VideoCaptioner 已退出：否则文件被占用会留下残留。
// 卸载阶段不能用 ExtractTemporaryFile（Inno 会报 fatal），因此改为运行随安装目录携带的
// {app}\_internal\_uninst\installer_stop_app.ps1（与安装器用的是同一份脚本）。
function RunStopHelperForUninstall(const LogPath: String): Boolean;
var
  PsFile, Params, CmdLine: String;
  ResultCode: Integer;
begin
  Result := False;
  PsFile := ExpandConstant('{app}\_internal\_uninst\installer_stop_app.ps1');
  if not FileExists(PsFile) then
  begin
    Log('RunStopHelperForUninstall: helper script missing: ' + PsFile);
    exit;
  end;
  Params := '-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + PsFile + '"';
  if LogPath <> '' then
    Params := Params + ' -LogFile "' + LogPath + '"';
  CmdLine := '/C ""' + ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe') + '" ' + Params + ' >NUL 2>&1"';
  Log('RunStopHelperForUninstall: running helper from app dir');
  if Exec(ExpandConstant('{sys}\cmd.exe'), CmdLine, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
  begin
    Log('RunStopHelperForUninstall: helper exit code=' + IntToStr(ResultCode));
    Result := (ResultCode = 0);
  end
  else
    Log('RunStopHelperForUninstall: failed to launch cmd/powershell');
end;

// 交互式卸载已由 Inno 自带提示确认（中文），用户点「确定」即代表同意；这里只做停止，不再二次询问。
// 静默卸载（/VERYSILENT）也遵循用户已下达的卸载指令停止程序（与安装时的“静默不代杀”不同：
// 卸载若不带 /PURGEKEEPDATA 之外的操作都会明确停止本程序，避免半卸载状态）。
procedure StopRunningAppForUninstall;
var
  LogPath: String;
  Attempt: Integer;
begin
  LogPath := ExpandConstant('{tmp}\vc_stop_app.log');
  for Attempt := 1 to 3 do
  begin
    if not IsAppRunning then
    begin
      Log('Uninstall: no running VideoCaptioner instance (attempt ' + IntToStr(Attempt) + ')');
      exit;
    end;
    Log('Uninstall: VideoCaptioner is running -> stopping it (attempt ' + IntToStr(Attempt) + ')');
    if RunStopHelperForUninstall(LogPath) then
    begin
      Sleep(600);
      if not IsAppRunning then
      begin
        Log('Uninstall: running instance stopped');
        exit;
      end;
    end
    else
      Sleep(700);
  end;
  Log('Uninstall: WARNING some VideoCaptioner processes may still be running');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataChoice: Integer;
  Tail: String;
  ScriptFile: String;
  OK: Boolean;
begin
  if CurUninstallStep = usUninstall then
  begin
    // 用户已确认卸载（或处于静默卸载）：先停掉正在运行的 GUI/CLI/看门狗，避免文件被占用留下残留
    StopRunningAppForUninstall;
    Tail := ReadCommandTail;
    Log('CurUninstallStepChanged(usUninstall): UninstallSilent=' + IntToStr(Ord(UninstallSilent)) + ' /PURGEDATA=' + IntToStr(Ord(TailHasSwitch(Tail, '/PURGEDATA'))));
    if UninstallSilent then
    begin
      if TailHasSwitch(Tail, '/PURGEDATA') then
      begin
        Log('Uninstall: silent with /PURGEDATA -> removing user data');
        ScriptFile := EnsurePurgeHelper;
        OK := RunPurgeHelper(ScriptFile);
        if not OK then
          Log('Uninstall: WARNING purge helper reported failure');
      end
      else
        Log('Uninstall: silent without /PURGEDATA -> keeping user data');
      exit;
    end;
    DataChoice := MsgBox(
      '是否同时删除 旧日字幕助手 VideoCaptioner 的用户数据？' + #13#10 + #13#10 +
      '将删除：%LOCALAPPDATA%\VideoCaptioner\videocaptioner 下的' + #13#10 +
      '  设置、已下载的语音模型与 Faster-Whisper 程序、字幕样式与字体、缓存、任务日志。' + #13#10 +
      '（模型与内置程序约 6 GB，可彻底释放磁盘空间）' + #13#10 + #13#10 +
      '不会删除：您的视频、字幕与输出文件，以及工作目录 %USERPROFILE%\VideoCaptioner 中的文件。' + #13#10 + #13#10 +
      '  「是」 = 卸载并一并删除用户数据（干净卸载，推荐）' + #13#10 +
      '  「否」 = 卸载程序但保留用户数据（以后重装可直接沿用设置和模型）',
      mbConfirmation, MB_YESNO);
    if DataChoice = IDYES then
    begin
      Log('Uninstall: user chose to REMOVE user data');
      ScriptFile := EnsurePurgeHelper;
      OK := RunPurgeHelper(ScriptFile);
      if not OK then
        MsgBox('未能完全清除用户数据目录：' + #13#10 +
               '%LOCALAPPDATA%\VideoCaptioner\videocaptioner' + #13#10 + #13#10 +
               '可能有个别文件正被其它程序占用。程序本身的卸载已完成；' + #13#10 +
               '您可以稍后关闭占用程序并手动删除该文件夹，或重新运行卸载程序再选择一次。',
               mbError, MB_OK);
    end
    else
      Log('Uninstall: user chose to KEEP user data');
  end
  else if CurUninstallStep = usPostUninstall then
  begin
    Log('Uninstall: post-uninstall cleanup done');
  end;
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  Log('InitializeUninstall: 旧日字幕助手 VideoCaptioner uninstaller starting');
end;
