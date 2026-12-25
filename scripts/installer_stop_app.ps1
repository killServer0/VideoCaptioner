# installer_stop_app.ps1
# r12: invoked by the installer ONLY after the user explicitly confirms stopping VideoCaptioner.
# Stops: GUI (VideoCaptioner.exe), CLI tasks (videocaptioner-cli.exe), crash watchdogs and their
# children (e.g. ffmpeg spawned by a task). ASCII-only on purpose: Windows PowerShell 5.1 reads
# BOM-less scripts as ANSI, so non-ASCII comments would break parsing.
#   * Watchdogs are stopped first so they cannot auto-restart a killed parent.
#   * Only VideoCaptioner.exe / videocaptioner-cli.exe and their descendants are touched.
#   * Exit 0 = all VideoCaptioner processes stopped; Exit 1 = processes remain.
param(
    [string]$LogFile = ""
)

$ErrorActionPreference = "SilentlyContinue"

function Write-Log {
    param([string]$Message)
    if ($LogFile) {
        try {
            $line = "[{0}] {1}" -f (Get-Date -Format "HH:mm:ss.fff"), $Message
            Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
        } catch {
        }
    }
}

function Get-AllProcesses {
    try {
        return @(Get-CimInstance -ClassName Win32_Process -ErrorAction Stop)
    } catch {
        try {
            return @(Get-WmiObject -Class Win32_Process -ErrorAction Stop)
        } catch {
            return @()
        }
    }
}

function Is-TargetName {
    param($Name)
    if (-not $Name) { return $false }
    $n = [string]$Name
    return ($n -ieq "VideoCaptioner.exe") -or ($n -ieq "videocaptioner-cli.exe")
}

function Is-Watchdog {
    param($Proc)
    if ([string]$Proc.Name -ine "videocaptioner-cli.exe") { return $false }
    $cmd = [string]$Proc.CommandLine
    # Frozen build: videocaptioner-cli.exe watchdog --parent-pid ...
    # Source build:  python -m ... watchdog ...
    return ($cmd -match '(?i)(^|[\s"])watchdog([\s"]|$)')
}

function Get-Descendants {
    param($Snapshot, [int[]]$Roots)
    $children = @{}
    foreach ($p in $Snapshot) {
        $ppid = [int]$p.ParentProcessId
        if (-not $children.ContainsKey($ppid)) {
            $children[$ppid] = New-Object System.Collections.Generic.List[int]
        }
        $children[$ppid].Add([int]$p.ProcessId)
    }
    $seen = New-Object System.Collections.Generic.HashSet[int]
    $queue = New-Object System.Collections.Generic.Queue[int]
    foreach ($r in $Roots) { [void]$queue.Enqueue($r) }
    while ($queue.Count -gt 0) {
        $cur = $queue.Dequeue()
        if ($children.ContainsKey($cur)) {
            foreach ($ch in $children[$cur]) {
                if ($seen.Add($ch)) { [void]$queue.Enqueue($ch) }
            }
        }
    }
    return @($seen)
}

Write-Log ("stop helper start")

for ($round = 1; $round -le 4; $round++) {
    $snap = Get-AllProcesses
    $targets = @($snap | Where-Object { $_.ProcessId -ne $PID -and (Is-TargetName $_.Name) })
    if ($targets.Count -eq 0) {
        Write-Log ("round {0}: no VideoCaptioner processes" -f $round)
        break
    }

    $watchdogs = @($targets | Where-Object { Is-Watchdog $_ })
    $summary = ($targets | ForEach-Object { "{0}:{1}(ppid {2})" -f $_.Name, $_.ProcessId, $_.ParentProcessId }) -join "; "
    Write-Log ("round {0}: found {1} process(es): {2}" -f $round, $targets.Count, $summary)
    foreach ($w in $watchdogs) {
        Write-Log ("  stopping watchdog pid {0}" -f $w.ProcessId)
        Stop-Process -Id ([int]$w.ProcessId) -Force -ErrorAction SilentlyContinue
    }
    if ($watchdogs.Count -gt 0) {
        Start-Sleep -Milliseconds 350
        $snap = Get-AllProcesses
        $targets = @($snap | Where-Object { $_.ProcessId -ne $PID -and (Is-TargetName $_.Name) })
    }

    # What is left: GUI / CLI tasks (and possibly freshly spawned children)
    $roots = @($targets | Where-Object { -not (Is-Watchdog $_) })
    if ($roots.Count -eq 0) {
        continue
    }
    $rootIds = [int[]]@($roots | ForEach-Object { [int]$_.ProcessId })
    $descIds = @(Get-Descendants -Snapshot $snap -Roots $rootIds)
    foreach ($d in $descIds) {
        $dp = $snap | Where-Object { $_.ProcessId -eq $d } | Select-Object -First 1
        if ($dp) {
            Write-Log ("  stopping child pid {0} name={1} (parent {2})" -f $dp.ProcessId, $dp.Name, $dp.ParentProcessId)
            Stop-Process -Id ([int]$dp.ProcessId) -Force -ErrorAction SilentlyContinue
        }
    }
    foreach ($t in $roots) {
        Write-Log ("  stopping pid {0} name={1}" -f $t.ProcessId, $t.Name)
        Stop-Process -Id ([int]$t.ProcessId) -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Milliseconds 600
}

Start-Sleep -Milliseconds 400
$left = @((Get-AllProcesses) | Where-Object { (Is-TargetName $_.Name) })
if ($left.Count -eq 0) {
    Write-Log "result: all VideoCaptioner processes stopped"
    exit 0
}
$remain = ($left | ForEach-Object { "{0}:{1}" -f $_.Name, $_.ProcessId }) -join ", "
Write-Log ("result: still running -> {0}" -f $remain)
exit 1
