; VideoCaptioner desktop installer (Inno Setup 6).
;
; Packages the PyInstaller onedir build (dist\VideoCaptioner) into ONE file:
;   VideoCaptioner-Setup-win64-<AppVersion>.exe
; Per-user install into %LOCALAPPDATA%\Programs\VideoCaptioner (no admin/UAC).
; Desktop shortcut points to the windowed GUI (VideoCaptioner.exe, no console).
; The CLI (videocaptioner-cli.exe) is installed in the same folder but is not
; placed on the desktop.  User data in %LOCALAPPDATA%\VideoCaptioner is never
; touched by install/uninstall.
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
AppName=VideoCaptioner
AppVersion={#AppVersion}
AppVerName=VideoCaptioner {#AppVersion}
AppPublisher=Weifeng (fork build by killServer0)
AppPublisherURL=https://github.com/killServer0/VideoCaptioner
AppSupportURL=https://github.com/killServer0/VideoCaptioner
AppUpdatesURL=https://github.com/killServer0/VideoCaptioner/releases
VersionInfoVersion={#AppVersionNumeric}
VersionInfoProductVersion={#AppVersionNumeric}
VersionInfoDescription=VideoCaptioner {#AppVersion} installer (fork build)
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
; ---- upgrade / running-app handling ----
; r12: 不再让 RestartManager 自动关闭旧版本（CloseApplications=no）。
; 旧版本（含 r11 及更早，它们不创建任何命名互斥量）是否在运行由 [Code] 里的
; PrepareToInstall + tasklist 检测：运行中会弹窗请用户手动退出后重试，绝不代杀进程。
; 旧版本检测/原位覆盖依赖上面的稳定 AppId + UsePreviousAppDir=yes。
CloseApplications=no
RestartApplications=no
AllowUNCPath=no
; No code signing (unsigned build); SmartScreen may warn on first run.
UninstallDisplayName=VideoCaptioner {#AppVersion}
UninstallDisplayIcon={app}\VideoCaptioner.exe
; Data written by the app lives in %LOCALAPPDATA%\VideoCaptioner; the
; uninstaller must not delete anything outside {app}.
[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式 / Create a desktop shortcut (VideoCaptioner GUI)"; GroupDescription: "附加任务 / Additional tasks:"; Flags: checkedonce

[Files]
; Entire onedir bundle: VideoCaptioner.exe (GUI), videocaptioner-cli.exe, _internal\...
Source: "{#AppDir}\*"; DestDir: "{app}"; Excludes: "*.log"; Flags: ignoreversion recursesubdirs createallsubdirs
; r12: helper used only after the user confirms "stop running app". dontcopy = embedded in the
; Setup EXE only; extracted to {tmp} on demand by ExtractTemporaryFile in RunStopHelper
; (PrepareToInstall runs before normal [Files] install, so deleteafterinstall would be too late).
Source: "{#SourcePath}\installer_stop_app.ps1"; DestDir: "{tmp}"; Flags: dontcopy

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
Name: "{group}\卸载 VideoCaptioner (Uninstall)"; Filename: "{uninstallexe}"; Comment: "卸载 VideoCaptioner（不会删除用户数据）"
Name: "{group}\VideoCaptioner 命令行帮助 (CLI help)"; Filename: "{app}\videocaptioner-cli.exe"; Parameters: "--help"; WorkingDir: "{app}"; Comment: "查看 videocaptioner-cli 帮助"; Flags: runminimized

[Run]
Filename: "{app}\VideoCaptioner.exe"; Description: "立即启动 VideoCaptioner / Launch VideoCaptioner now"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; nothing to run: uninstall only removes files installed under {app}.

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
  if Exec(ExpandConstant('{cmd}'), CmdLine, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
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
  LogPath: String;
begin
  Result := '';
  NeedsRestart := False;
  LogPath := ExpandConstant('{tmp}\vc_stop_app.log');
  for Attempt := 1 to 3 do
  begin
    if not IsAppRunning then
    begin
      Log('PrepareToInstall: no running VideoCaptioner instance (attempt ' + IntToStr(Attempt) + ')');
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
  PrevVersion: String;
  UpgradeNote: String;
begin
  UpgradeNote := '';
  if FindPreviousInstall(PrevVersion) then
  begin
    Log('UpdateReadyMemo: previous install detected, version=' + PrevVersion);
    if PrevVersion <> '{#AppVersion}' then
      UpgradeNote := '检测到已安装旧版本：VideoCaptioner ' + PrevVersion + NewLine +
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
