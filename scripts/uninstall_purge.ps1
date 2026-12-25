param(
    [string]$DataDir = "",
    [string]$AllowedRoot = "",
    [string]$LogFile = ""
)
# r14 installer helper (pure ASCII: Windows PowerShell 5.1 reads BOM-less scripts as ANSI).
# Removes ONLY this application's per-user data folder when the user chose "also delete my data"
# on the uninstaller's confirmation dialog.  Never touches videos/subtitles/outputs.
$ErrorActionPreference = "SilentlyContinue"

$script:Failed = $false

function Write-Log([string]$Message) {
    if ([string]::IsNullOrEmpty($LogFile)) { return }
    try {
        $stamp = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
        $enc = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::AppendAllText($LogFile, ("$stamp $Message`r`n"), $enc)
    } catch { }
}

function Remove-Tree([string]$Path) {
    # Recursive delete that copes with read-only files, junctions and paths longer than MAX_PATH.
    if ([string]::IsNullOrEmpty($Path)) { return }
    $ext = $Path
    if ($ext.Length -ge 240 -and -not $ext.StartsWith("\\?\")) { $ext = "\\?\" + $ext }
    $attr = -1
    try { $attr = [int][System.IO.File]::GetAttributes($ext) } catch { return }
    if (($attr -band [int][System.IO.FileAttributes]::Directory) -ne 0) {
        if (($attr -band [int][System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            # junction / symlink: delete the link itself, never follow it
            try { [System.IO.Directory]::Delete($ext, $false) } catch { $script:Failed = $true }
            return
        }
        $entries = $null
        try { $entries = [System.IO.Directory]::GetFileSystemEntries($ext) } catch { $entries = $null; $script:Failed = $true }
        if ($entries -ne $null) {
            foreach ($e in $entries) { Remove-Tree $e }
        }
        if (-not $script:Failed) {
            try { [System.IO.Directory]::Delete($ext, $false) } catch { $script:Failed = $true }
        }
    } else {
        try {
            if (($attr -band [int][System.IO.FileAttributes]::ReadOnly) -ne 0) {
                [System.IO.File]::SetAttributes($ext, [System.IO.FileAttributes](($attr -band (-bnot [int][System.IO.FileAttributes]::ReadOnly))))
            }
            [System.IO.File]::Delete($ext)
        } catch { $script:Failed = $true }
    }
}

function Test-Exists([string]$Path) {
    if ([string]::IsNullOrEmpty($Path)) { return $false }
    $ext = $Path
    if ($ext.Length -ge 240 -and -not $ext.StartsWith("\\?\")) { $ext = "\\?\" + $ext }
    return ([System.IO.Directory]::Exists($ext) -or [System.IO.File]::Exists($ext))
}

try {
    $base = $env:LOCALAPPDATA
    if ([string]::IsNullOrEmpty($AllowedRoot)) {
        if ([string]::IsNullOrEmpty($base)) { Write-Log "ERROR: LOCALAPPDATA is empty"; exit 8 }
        $AllowedRoot = Join-Path $base "VideoCaptioner"
    }
    if ([string]::IsNullOrEmpty($DataDir)) {
        $DataDir = Join-Path $AllowedRoot "videocaptioner"
    }
    $allowed = [System.IO.Path]::GetFullPath($AllowedRoot).TrimEnd("\")
    $target = [System.IO.Path]::GetFullPath($DataDir).TrimEnd("\")

    # Safety guards: only ever delete <...>\VideoCaptioner\videocaptioner and its children.
    if (-not $allowed.EndsWith("\VideoCaptioner", [System.StringComparison]::OrdinalIgnoreCase)) {
        Write-Log "ERROR: allowed root is not a VideoCaptioner folder: $allowed"
        exit 2
    }
    if (-not $target.StartsWith(($allowed + "\"), [System.StringComparison]::OrdinalIgnoreCase)) {
        Write-Log "ERROR: target is outside the allowed root: $target"
        exit 3
    }
    if ($target -eq $allowed) {
        Write-Log "ERROR: refusing to delete the allowed root itself: $target"
        exit 4
    }
    if ($target.Length -le ($allowed.Length + 1)) {
        Write-Log "ERROR: target path too short: $target"
        exit 5
    }

    Write-Log "purge target: $target"
    if (-not (Test-Exists $target)) {
        Write-Log "target does not exist (already clean)"
    } else {
        $round = 0
        while ($round -lt 6) {
            $round++
            $script:Failed = $false
            Remove-Tree $target
            if (-not (Test-Exists $target)) { break }
            Start-Sleep -Milliseconds 500
        }
        if (Test-Exists $target) {
            Write-Log "FAILED: data folder still exists after $round rounds: $target"
            exit 1
        }
        Write-Log "removed data folder after $round round(s)"
    }

    # Remove now-empty parent folders (VideoCaptioner\videocaptioner parent chain); only if empty.
    $p = $allowed
    for ($i = 0; $i -lt 3; $i++) {
        if ([string]::IsNullOrEmpty($p) -or -not (Test-Exists $p)) { break }
        try {
            [System.IO.Directory]::Delete($p, $false)
            Write-Log "removed empty folder: $p"
        } catch {
            Write-Log "kept non-empty folder: $p"
            break
        }
        $p = [System.IO.Path]::GetDirectoryName($p)
        if ($i -ge 0 -and $p -ne $allowed -and -not $p.EndsWith("VideoCaptioner", [System.StringComparison]::OrdinalIgnoreCase)) { break }
    }

    # The default work directory (%USERPROFILE%\VideoCaptioner) may hold the user's outputs:
    # NEVER delete it here; only remove it when it is completely empty.
    $work = Join-Path $env:USERPROFILE "VideoCaptioner"
    if (Test-Exists $work) {
        try {
            [System.IO.Directory]::Delete($work, $false)
            Write-Log "removed empty default work folder: $work"
        } catch {
            Write-Log "kept default work folder (contains files): $work"
        }
    }

    Write-Log "result: OK"
    exit 0
} catch {
    Write-Log ("ERROR: " + $_.Exception.Message)
    exit 9
}
