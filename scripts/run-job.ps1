<#
.SYNOPSIS
  Runs one tracked job with a deadline and records it in <RunsDir>\<RunId>.json.

.DESCRIPTION
  Record fields: run_id, ticket, command line, status (running, passed, failed, timeout,
  launch_failed), exit_code, log and err paths, started, deadline, finished. Environment values
  are never recorded. The command is resolved with Get-Command: .exe runs directly, .cmd/.bat
  through cmd /c, .ps1 through powershell -File. At the deadline the whole process tree is killed
  (taskkill /T /F) and the status is timeout.

  Exit code: the job's own exit code; 124 on timeout; 125 if the RunId already has a record;
  126 if the job could not be launched.

.EXAMPLE
  .\scripts\run-job.ps1 -RunId t1-check -Ticket T-1 -Minutes 15 -Command powershell `
    -Arguments '-NoProfile -File scripts\check.ps1 -Path D:\SoftwareEng\VoidFoundry-ui'
#>
param(
  [Parameter(Mandatory)] [string] $RunId,
  [Parameter(Mandatory)] [string] $Ticket,
  [Parameter(Mandatory)] [int] $Minutes,
  [Parameter(Mandatory)] [string] $Command,
  [string] $Arguments = '',
  [string] $StdinFile = '',
  [string] $WorkingDirectory = '',
  [string] $RunsDir = 'D:\SoftwareEng\VoidFoundryWorkspaces\runs'
)
$ErrorActionPreference = 'Stop'

if ($RunId -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$') { Write-Host "Invalid RunId '$RunId'." -ForegroundColor Red; exit 125 }
New-Item -ItemType Directory -Force -Path $RunsDir | Out-Null
$rec = Join-Path $RunsDir "$RunId.json"
$log = Join-Path $RunsDir "$RunId.log"
$err = Join-Path $RunsDir "$RunId.err"

# Reserve the record atomically: CreateNew fails if the file exists.
try {
  $fs = [System.IO.File]::Open($rec, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
  $fs.Close()
} catch [System.IO.IOException] {
  Write-Host "[$RunId] refused: a record for this RunId already exists ($rec)." -ForegroundColor Red
  exit 125
}

$started = Get-Date
$deadline = $started.AddMinutes($Minutes)
$commandLine = ("$Command $Arguments").Trim()

function Save([string] $status, $code) {
  $finished = $null
  if ($status -ne 'running') { $finished = (Get-Date).ToString('s') }
  [ordered]@{
    run_id = $RunId; ticket = $Ticket; command = $commandLine; status = $status; exit_code = $code
    log = $log; err = $err; started = $started.ToString('s'); deadline = $deadline.ToString('s'); finished = $finished
  } | ConvertTo-Json | Set-Content -Path $rec -Encoding utf8
}
Save 'running' $null

function Fail-Launch([string] $why) {
  Save 'launch_failed' $null
  Write-Host "[$RunId] launch failed: $why" -ForegroundColor Red
  exit 126
}

# Resolve the command. Prefer real applications (.exe, .cmd, .bat) over .ps1 shims.
$resolved = Get-Command $Command -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $resolved) { $resolved = Get-Command $Command -CommandType ExternalScript -ErrorAction SilentlyContinue | Select-Object -First 1 }
if (-not $resolved) { Fail-Launch "cannot resolve '$Command'" }
$path = $resolved.Source
$ext = [System.IO.Path]::GetExtension($path).ToLowerInvariant()
switch ($ext) {
  { $_ -in '.cmd', '.bat' } { $file = $env:ComSpec; $argLine = "/c `"`"$path`" $Arguments`"" }
  '.ps1' { $file = (Get-Command powershell.exe).Source; $argLine = "-NoProfile -ExecutionPolicy Bypass -File `"$path`" $Arguments" }
  default { $file = $path; $argLine = $Arguments }
}

$sp = @{ FilePath = $file; RedirectStandardOutput = $log; RedirectStandardError = $err; NoNewWindow = $true; PassThru = $true }
if ($argLine) { $sp.ArgumentList = $argLine }
if ($StdinFile) {
  if (-not (Test-Path -LiteralPath $StdinFile -PathType Leaf)) { Fail-Launch 'StdinFile not found' }
  $sp.RedirectStandardInput = $StdinFile
}
if ($WorkingDirectory) {
  if (-not (Test-Path -LiteralPath $WorkingDirectory -PathType Container)) { Fail-Launch 'WorkingDirectory not found' }
  $sp.WorkingDirectory = $WorkingDirectory
}

try { $p = Start-Process @sp } catch { Fail-Launch $_.Exception.Message }
if (-not $p) { Fail-Launch 'no process' }
$null = $p.Handle   # keep the handle so ExitCode is readable after WaitForExit(ms)
Write-Host "[$RunId] $Ticket started, deadline $($deadline.ToString('HH:mm:ss')), log $log" -ForegroundColor Cyan

$remaining = [int][Math]::Max(0, ($deadline - (Get-Date)).TotalMilliseconds)
if (-not $p.WaitForExit($remaining)) {
  & taskkill.exe /PID $p.Id /T /F *> $null
  $null = $p.WaitForExit(10000)
  Save 'timeout' $null
  Write-Host "[$RunId] TIMEOUT at deadline; process tree stopped." -ForegroundColor Red
  exit 124
}
$p.WaitForExit()   # flush redirected streams
$code = $p.ExitCode
Save $(if ($code -eq 0) { 'passed' } else { 'failed' }) $code
Write-Host "[$RunId] exit code $code" -ForegroundColor Cyan
exit $code
