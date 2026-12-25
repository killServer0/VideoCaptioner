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
CloseApplications=yes
CloseApplicationsFilter=*.exe
RestartApplications=no
AllowUNCPath=no
; No code signing (unsigned build); SmartScreen may warn on first run.
UninstallDisplayName=VideoCaptioner {#AppVersion}
UninstallDisplayIcon={app}\VideoCaptioner.exe
AppMutex=VideoCaptionerSetupMutex
; Data written by the app lives in %LOCALAPPDATA%\VideoCaptioner; the
; uninstaller must not delete anything outside {app}.
[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式 / Create a desktop shortcut (VideoCaptioner GUI)"; GroupDescription: "附加任务 / Additional tasks:"; Flags: checkedonce

[Files]
; Entire onedir bundle: VideoCaptioner.exe (GUI), videocaptioner-cli.exe, _internal\...
Source: "{#AppDir}\*"; DestDir: "{app}"; Excludes: "*.log"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; Desktop + Start menu shortcuts point ONLY to the windowed GUI executable.
Name: "{autodesktop}\VideoCaptioner"; Filename: "{app}\VideoCaptioner.exe"; WorkingDir: "{app}"; Comment: "VideoCaptioner 旧日字幕助手（图形界面，无控制台窗口）"; Tasks: desktopicon
Name: "{group}\VideoCaptioner"; Filename: "{app}\VideoCaptioner.exe"; WorkingDir: "{app}"; Comment: "VideoCaptioner 旧日字幕助手（图形界面）"
Name: "{group}\卸载 VideoCaptioner / Uninstall VideoCaptioner"; Filename: "{uninstallexe}"
Name: "{group}\VideoCaptioner 命令行帮助 / CLI help"; Filename: "{app}\videocaptioner-cli.exe"; Parameters: "--help"; WorkingDir: "{app}"; Flags: runminimized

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

// Show a short note on the ready page about what gets installed where.
function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo,
  MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: String): String;
begin
  Result := MemoDirInfo + NewLine + NewLine +
            '安装内容：VideoCaptioner 图形界面（VideoCaptioner.exe，全程无控制台窗口）' + NewLine +
            '          命令行工具（videocaptioner-cli.exe，仅命令行使用）' + NewLine +
            '          内置 ffmpeg / ffprobe 与字幕样式、字体' + NewLine +
            '用户数据保留在 %LOCALAPPDATA%\VideoCaptioner，升级与卸载都不会删除。' + NewLine + NewLine +
            MemoTasksInfo;
end;
