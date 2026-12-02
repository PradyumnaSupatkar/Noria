# One command for the A/B/C measurement. It starts a hidden worker that survives this window, keeps the PC awake while it
# runs, and goes on from its checkpoints when started again after a crash, a restart or a stop.
#
#   powershell -ExecutionPolicy Bypass -File D:\Aqua\tools\run_abc.ps1           start, or go on
#   powershell -ExecutionPolicy Bypass -File D:\Aqua\tools\run_abc.ps1 -Status   progress
#   powershell -ExecutionPolicy Bypass -File D:\Aqua\tools\run_abc.ps1 -Stop     stop (checkpoints stay)
param([switch]$Status, [switch]$Stop, [switch]$Worker, [switch]$DryRun, [string]$Out = "",
      [string]$Heldout = "D:\NoriaHeldout\heldout-v2.json", [string]$Ids = "D:\NoriaHeldout\unwanted-ids-v2.txt")

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$Bench = Join-Path $Root "tools\benchmark_agent.py"

# The newest unfinished folder goes on; otherwise a new one for today.
if (-not $Out) {
    $open = Get-ChildItem (Join-Path $Root "benchmarks") -Directory -Filter "abc-*" |
        Where-Object { -not (Test-Path (Join-Path $_.FullName "REPORT.md")) } | Sort-Object Name | Select-Object -Last 1
    if ($open) { $Out = $open.FullName }
    else {
        $name = "abc-" + (Get-Date -Format "yyyy-MM-dd"); $Out = Join-Path $Root "benchmarks\$name"; $n = 2
        while (Test-Path $Out) { $Out = Join-Path $Root "benchmarks\$name-$n"; $n++ }
        if ($Status -or $Stop) {
            $done = Get-ChildItem (Join-Path $Root "benchmarks") -Directory -Filter "abc-*" | Sort-Object Name | Select-Object -Last 1
            if ($done) { $Out = $done.FullName }
        }
    }
}
$Log = Join-Path $Out "progress.log"
$PidFile = Join-Path $Out "worker.pid"
$Check = Join-Path (Split-Path -Parent $Heldout) ("checkpoints\" + (Split-Path -Leaf $Out))

function Write-Progress-Line([string]$text) {
    Add-Content -Path $Log -Value ("{0}  {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $text) -Encoding utf8
}
function Get-WorkerProcess {
    if (-not (Test-Path $PidFile)) { return $null }
    $id = [int](Get-Content $PidFile -TotalCount 1)
    $p = Get-CimInstance Win32_Process -Filter "ProcessId=$id" -ErrorAction SilentlyContinue
    if ($p -and $p.CommandLine -match "run_abc\.ps1") { return $p }
    return $null
}

# Held-out: C twice, B once, A once; then the regular suites for C. A unit that has its result file is done.
$units = @(
    @{ Name = "heldout-C"; Done = "heldout-C.json"; Args = @("--interpret", "on", "--confident", "on", "--heldout", $Heldout, "--runs", "2",
        "--heldout-ids", $Ids, "--heldout-json", (Join-Path $Out "heldout-C.json"), "--heldout-checkpoint", (Join-Path $Check "C.jsonl")) },
    @{ Name = "heldout-B"; Done = "heldout-B.json"; Args = @("--interpret", "on", "--confident", "off", "--heldout", $Heldout, "--runs", "1",
        "--heldout-json", (Join-Path $Out "heldout-B.json"), "--heldout-checkpoint", (Join-Path $Check "B.jsonl")) },
    @{ Name = "heldout-A"; Done = "heldout-A.json"; Args = @("--interpret", "off", "--confident", "off", "--heldout", $Heldout, "--runs", "1",
        "--heldout-json", (Join-Path $Out "heldout-A.json"), "--heldout-checkpoint", (Join-Path $Check "A.jsonl")) },
    @{ Name = "regular-C"; Done = "regular-C-summary.json"; Args = @("--interpret", "on", "--confident", "on", "--extra", "--long", "--youtube",
        "--memory", "--ui", "--files", "--apps", "--web", "--runs", "1", "--output", ("../" + (Split-Path -Leaf $Out) + "/regular-C")) }
)

if ($Status) {
    $p = Get-WorkerProcess
    if ($p) { "Running (PID $($p.ProcessId))." } else { "Not running." }
    "Folder: $Out"
    if (Test-Path $Log) { Get-Content $Log -Tail 8 }
    if (Test-Path $Check) {
        Get-ChildItem $Check -Filter *.jsonl | ForEach-Object { "{0}: {1} case runs finished" -f $_.BaseName, ((Get-Content $_.FullName | Measure-Object).Count - 1) }
    }
    exit 0
}
if ($Stop) {
    $p = Get-WorkerProcess
    if (-not $p) { "Not running."; exit 0 }
    # Only this worker and the Python processes it started.
    $all = Get-CimInstance Win32_Process
    $tree = @($p.ProcessId); $grown = $true
    while ($grown) {
        $grown = $false
        foreach ($c in $all) { if (($tree -contains $c.ParentProcessId) -and -not ($tree -contains $c.ProcessId)) { $tree += $c.ProcessId; $grown = $true } }
    }
    foreach ($id in ($tree | Sort-Object -Descending)) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }
    Write-Progress-Line "Stopped by the user."
    "Stopped. Start the script again to go on from the checkpoints."
    exit 0
}

if (-not (Test-Path $Python)) { throw "Python was not found at $Python." }
if (-not (Test-Path $Heldout)) { throw "The held-out file was not found: $Heldout. Put it there, then start this again." }
if ($DryRun) {
    "Folder: $Out"
    foreach ($u in $units) { "{0}: {1}" -f $u.Name, ($(if (Test-Path (Join-Path $Out $u.Done)) { "done" } else { "python tools\benchmark_agent.py " + ($u.Args -join " ") })) }
    exit 0
}

if (-not $Worker) {
    New-Item -ItemType Directory -Force -Path $Out | Out-Null
    $p = Get-WorkerProcess
    if ($p) { "Already running (PID $($p.ProcessId)). See: $Log"; exit 0 }
    $arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Worker -Out `"$Out`" -Heldout `"$Heldout`" -Ids `"$Ids`""
    # Created through WMI, so it belongs to no window or job: closing this terminal or editor does not end it.
    $made = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine = "powershell.exe -WindowStyle Hidden $arguments"; CurrentDirectory = $Root }
    if ($made.ReturnValue -ne 0) { throw "The worker could not start (code $($made.ReturnValue))." }
    "Started (PID $($made.ProcessId)). It goes on when this window closes."
    "Progress: $Log"
    "Report:   $(Join-Path $Out 'REPORT.md')"
    exit 0
}

# ---- the worker ----
Set-Content -Path $PidFile -Value $PID -Encoding ascii
$lock = $null
try { $lock = [System.IO.File]::Open((Join-Path $Out "worker.lock"), "OpenOrCreate", "ReadWrite", "None") }
catch { Write-Progress-Line "Another worker holds the lock; this one ends."; exit 1 }
Add-Type -Namespace Noria -Name Power -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint esFlags);'
$continuous = [uint32]2147483648; $system = [uint32]1
$env:PYTHONIOENCODING = "utf-8"
$ErrorActionPreference = "Continue"
try {
    Write-Progress-Line "Worker $PID started."
    foreach ($u in $units) {
        $target = Join-Path $Out $u.Done
        if (Test-Path $target) { Write-Progress-Line "$($u.Name): already done."; continue }
        Write-Progress-Line "$($u.Name): started."
        $file = Join-Path $Out ($u.Name + ".log")
        $quoted = (@("-B", $Bench) + $u.Args | ForEach-Object { '"' + $_ + '"' }) -join " "
        $p = Start-Process -FilePath $Python -ArgumentList $quoted -WorkingDirectory $Root -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput $file -RedirectStandardError (Join-Path $Out ($u.Name + ".err.log"))
        $null = $p.Handle  # Keeps the exit code readable.
        while (-not $p.HasExited) {
            [void][Noria.Power]::SetThreadExecutionState($continuous -bor $system)  # The PC stays awake; the screen may turn off.
            Start-Sleep -Seconds 20
        }
        if ($p.ExitCode -ne 0 -or -not (Test-Path $target)) {
            Write-Progress-Line "$($u.Name): FAILED (exit code $($p.ExitCode)); see $file. Start the script again to go on."
            exit 1
        }
        Write-Progress-Line "$($u.Name): done."
    }
    & $Python -B (Join-Path $Root "tools\abc_report.py") $Out *> (Join-Path $Out "report.log")
    if (Test-Path (Join-Path $Out "REPORT.md")) { Write-Progress-Line "Finished: REPORT.md written." }
    else { Write-Progress-Line "The report could not be written; see report.log." }
}
finally {
    [void][Noria.Power]::SetThreadExecutionState($continuous)  # The PC may sleep again.
    if ($lock) { $lock.Close() }
    Remove-Item $PidFile -ErrorAction SilentlyContinue
}
