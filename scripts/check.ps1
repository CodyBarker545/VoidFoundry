<#
.SYNOPSIS
  One-command candidate check: backend suite, Alembic single head, frontend tests and build.

.DESCRIPTION
  Prints the tree fingerprint (HEAD sha plus a hash of the uncommitted diff and untracked files),
  runs the four parts, and writes <Workspaces>\runs\check-<sha>-<hash>-<time>.json (summary) plus
  one .log per part. Exits 0 only if every part passed. Meant to be run through scripts\run-job.ps1.
  Backend tests run with TEMP/TMP inside the workspaces root, VF_MODEL_CALL_BUDGET=0 and
  -p no:cacheprovider. Environment values are never recorded.

  -Python overrides the interpreter. Default: <Path>\.venv, else the platform checkout's .venv.
  -SkipBackend / -SkipFrontend run a subset (recorded as "skipped" in the summary; the exit code
  is then still 0 only if the parts that ran passed, so a subset is not a full check).

  Pass or fail comes only from each tool's own exit code (alembic also needs exactly one head).
  Reading or parsing a log can fail without changing that: the step then carries collection_error.
  -Trace (off by default) loads the observe-only vf_trace and vf_diag pytest plugins from -TraceDir for
  the backend step and records the two output paths in the summary. -PytestTarget/-PytestArgs narrow the
  backend run, -DryRun prints the commands without running anything, -SimulateLogLoss is a test hook that
  deletes each log before it is parsed.
#>
param(
  [string] $Path = (Split-Path -Parent $PSScriptRoot),
  [int] $Workers = 4,
  [string] $Workspaces = 'D:\SoftwareEng\VoidFoundryWorkspaces',
  [string] $Python = '',
  [switch] $SkipBackend,
  [switch] $SkipFrontend,
  [switch] $Trace,
  [string] $TraceDir = 'D:\SoftwareEng\VoidFoundryWorkspaces\diag',
  [string] $PytestTarget = 'backend/tests',
  [string] $PytestArgs = '',
  [switch] $DryRun,
  [switch] $SimulateLogLoss
)
$ErrorActionPreference = 'Stop'
$Path = (Resolve-Path -LiteralPath $Path).Path
$Workspaces = (Resolve-Path -LiteralPath $Workspaces).Path
$runs = Join-Path $Workspaces 'runs'
New-Item -ItemType Directory -Force -Path $runs | Out-Null

function Invoke-Git { & git -C $Path @args }

# --- fingerprint -----------------------------------------------------------------------------
$head = (Invoke-Git rev-parse HEAD).Trim()
$branch = (Invoke-Git branch --show-current).Trim()
$sha = [System.Security.Cryptography.SHA256]::Create()
function Hash-Bytes([byte[]] $b) { ([BitConverter]::ToString($sha.ComputeHash($b)) -replace '-', '').ToLowerInvariant() }
$diffText = (Invoke-Git diff HEAD --binary | Out-String)
$parts = @("diff:" + (Hash-Bytes ([Text.Encoding]::UTF8.GetBytes($diffText))))
$untracked = @(Invoke-Git ls-files --others --exclude-standard | Sort-Object)
foreach ($u in $untracked) {
  $f = Join-Path $Path $u
  if (Test-Path -LiteralPath $f -PathType Leaf) { $parts += "$u=" + (Hash-Bytes ([IO.File]::ReadAllBytes($f))) }
}
$dirtyHash = (Hash-Bytes ([Text.Encoding]::UTF8.GetBytes(($parts -join "`n")))).Substring(0, 16)
$clean = (-not $diffText.Trim()) -and ($untracked.Count -eq 0)
$fingerprint = if ($clean) { "$head+clean" } else { "$head+$dirtyHash" }
Write-Host "tree: $Path ($branch)"
Write-Host "fingerprint: $fingerprint (uncommitted: $(-not $clean), untracked files: $($untracked.Count))"

# --- interpreter -----------------------------------------------------------------------------
if (-not $Python) {
  foreach ($c in @((Join-Path $Path '.venv\Scripts\python.exe'), 'D:\SoftwareEng\VoidFoundry\.venv\Scripts\python.exe')) {
    if (Test-Path -LiteralPath $c) { $Python = $c; break }
  }
}
if (-not $SkipBackend -and (-not $Python -or -not (Test-Path -LiteralPath $Python))) { throw 'No Python interpreter found; pass -Python.' }

# --- environment (process scope only) --------------------------------------------------------
$env:TEMP = $Workspaces; $env:TMP = $Workspaces
$env:VF_MODEL_CALL_BUDGET = '0'
if ($Workspaces -ne 'D:\SoftwareEng\VoidFoundryWorkspaces') { $env:VF_TEST_WORKSPACES = $Workspaces }

$stamp = (Get-Date).ToString('yyyyMMdd-HHmmss')
$base = "check-$($head.Substring(0, 8))-$($dirtyHash.Substring(0, 6))-$stamp"
$summaryPath = Join-Path $runs "$base.json"

function Strip([string] $s) { $s -replace "\x1b\[[0-9;]*[A-Za-z]", '' }

# The tool's own exit code is the only thing that decides pass or fail. Log reading and parsing
# happen afterwards in Collect, which can only add a collection_error warning to the step.
function Run-Part([string] $name, [string] $exe, [string] $argLine) {
  $log = Join-Path $runs "$base.$name.log"
  if ($DryRun) {
    Write-Host "[dry-run] $name`: $exe $argLine"
    return [pscustomobject]@{ name = $name; exit_code = 0; seconds = 0; log = $log }
  }
  $t0 = Get-Date
  $p = Start-Process -FilePath $exe -ArgumentList $argLine -WorkingDirectory $Path -NoNewWindow -PassThru `
    -RedirectStandardOutput $log -RedirectStandardError "$log.err"
  $null = $p.Handle
  $p.WaitForExit()
  [pscustomobject]@{ name = $name; exit_code = $p.ExitCode; seconds = [int]((Get-Date) - $t0).TotalSeconds; log = $log }
}

# Runs $parse with the stripped log text; returns @{ data = <parse result or $null>; collection_error = <msg or $null> }.
function Collect($r, [scriptblock] $parse) {
  try {
    if ($DryRun) { return @{ data = $null; collection_error = $null } }
    if ($SimulateLogLoss) { Remove-Item -LiteralPath $r.log, "$($r.log).err" -Force -ErrorAction SilentlyContinue }
    $out = Get-Content -LiteralPath $r.log -Raw -ErrorAction Stop
    $err = Get-Content -LiteralPath "$($r.log).err" -Raw -ErrorAction SilentlyContinue
    $text = Strip ("$out`n$err")
    return @{ data = (& $parse $text); collection_error = $null }
  } catch {
    return @{ data = $null; collection_error = "$($r.name): $($_.Exception.Message)" }
  }
}
function Add-Collect($step, $col) {
  if ($col.collection_error) { $step.collection_error = $col.collection_error; $step.warnings = @("collection_error: $($col.collection_error)") }
}

$results = [ordered]@{}
function Skipped($name) { [ordered]@{ status = 'skipped' } }

# --- tracing (opt-in) ------------------------------------------------------------------------
$traceInfo = [ordered]@{ enabled = [bool]$Trace }
$pytestPlugins = ''
if ($Trace) {
  $traceOut = Join-Path $runs "$base-trace.jsonl"
  $diagOut = Join-Path $runs "$base-diag.jsonl"
  $traceInfo.trace_dir = $TraceDir; $traceInfo.trace_out = $traceOut; $traceInfo.diag_out = $diagOut
  $pytestPlugins = ' -p vf_trace -p vf_diag'
}
$backendArgs = "-m pytest $PytestTarget -q -n $Workers -p no:cacheprovider -rfE$pytestPlugins"
if ($PytestArgs) { $backendArgs += " $PytestArgs" }

# --- backend ---------------------------------------------------------------------------------
if ($SkipBackend) { $results.backend = Skipped; $results.alembic_heads = Skipped } else {
  $savedPath = $env:PYTHONPATH; $savedTrace = $env:VF_TRACE_OUT; $savedDiag = $env:VF_DIAG_OUT; $savedObs = $env:VF_TRACE_OBSERVE
  if ($Trace) {
    $env:PYTHONPATH = if ($savedPath) { "$TraceDir;$savedPath" } else { $TraceDir }
    $env:VF_TRACE_OUT = $traceOut; $env:VF_DIAG_OUT = $diagOut; $env:VF_TRACE_OBSERVE = '120'
    if ($DryRun) { Write-Host "[dry-run] env: PYTHONPATH=$env:PYTHONPATH VF_TRACE_OUT=$traceOut VF_DIAG_OUT=$diagOut VF_TRACE_OBSERVE=120" }
  } elseif ($DryRun) { Write-Host '[dry-run] env: no trace variables set' }
  try { $r = Run-Part 'backend' $Python $backendArgs }
  finally { $env:PYTHONPATH = $savedPath; $env:VF_TRACE_OUT = $savedTrace; $env:VF_DIAG_OUT = $savedDiag; $env:VF_TRACE_OBSERVE = $savedObs }
  $col = Collect $r {
    param($text)
    $lines = @($text -split "`r?`n")
    $failures = @($lines | Where-Object { $_ -match '^(FAILED|ERROR) ' } | ForEach-Object { $_.Trim() })
    $counts = [ordered]@{}
    $summary = ($lines | Where-Object { $_ -match '\d+ (passed|failed|error)' } | Select-Object -Last 1)
    if ($summary) { foreach ($m in [regex]::Matches($summary, '(\d+) (passed|failed|skipped|errors?|xfailed|xpassed|warnings?)')) { $counts[$m.Groups[2].Value] = [int]$m.Groups[1].Value } }
    @{ counts = $counts; failures = $failures }
  }
  $results.backend = [ordered]@{ status = $(if ($r.exit_code -eq 0) { 'passed' } else { 'failed' }); exit_code = $r.exit_code
    seconds = $r.seconds; counts = $(if ($col.data) { $col.data.counts } else { [ordered]@{} }); failures = @(if ($col.data) { $col.data.failures }); log = $r.log }
  Add-Collect $results.backend $col

  $a = Run-Part 'alembic' $Python '-m alembic heads'
  $col = Collect $a {
    param($text)
    @{ heads = @($text -split "`r?`n" | Where-Object { $_ -match '\(head\)' } | ForEach-Object { $_.Trim() }) }
  }
  # Exactly one head is required. If the log cannot be read the head count is unknown and is not judged.
  $heads = @(if ($col.data) { $col.data.heads })
  $ok = ($a.exit_code -eq 0) -and ($heads.Count -eq 1 -or -not $col.data)
  $results.alembic_heads = [ordered]@{ status = $(if ($ok) { 'passed' } else { 'failed' }); exit_code = $a.exit_code
    seconds = $a.seconds; head_count = $(if ($col.data) { $heads.Count } else { $null }); heads = $heads; log = $a.log }
  Add-Collect $results.alembic_heads $col
}

# --- frontend --------------------------------------------------------------------------------
if ($SkipFrontend) { $results.frontend_tests = Skipped; $results.frontend_build = Skipped } else {
  $npm = (Get-Command npm.cmd -CommandType Application | Select-Object -First 1).Source
  $t = Run-Part 'frontend-tests' $env:ComSpec "/c `"`"$npm`" test --prefix frontend`""
  $col = Collect $t {
    param($text)
    $lines = @($text -split "`r?`n")
    $counts = [ordered]@{}
    foreach ($line in ($lines | Where-Object { $_ -match '^\s*(Test Files|Tests)\s' })) {
      $key = ($line -replace '^\s*(Test Files|Tests)\s.*$', '$1').ToLowerInvariant().Replace(' ', '_')
      foreach ($m in [regex]::Matches($line, '(\d+) (passed|failed|skipped)')) { $counts["$key.$($m.Groups[2].Value)"] = [int]$m.Groups[1].Value }
    }
    $tf = @($lines | Where-Object { $_ -match '^\s*(FAIL|Ã—|âœ—)\s' } | ForEach-Object { $_.Trim() } | Select-Object -First 50)
    @{ counts = $counts; failures = $tf }
  }
  $results.frontend_tests = [ordered]@{ status = $(if ($t.exit_code -eq 0) { 'passed' } else { 'failed' }); exit_code = $t.exit_code
    seconds = $t.seconds; counts = $(if ($col.data) { $col.data.counts } else { [ordered]@{} }); failures = @(if ($col.data) { $col.data.failures }); log = $t.log }
  Add-Collect $results.frontend_tests $col

  $b = Run-Part 'frontend-build' $env:ComSpec "/c `"`"$npm`" run build --prefix frontend`""
  $col = Collect $b {
    param($text)
    @{ failures = @($text -split "`r?`n" | Where-Object { $_ -match 'error' } | ForEach-Object { $_.Trim() } | Select-Object -First 20) }
  }
  $results.frontend_build = [ordered]@{ status = $(if ($b.exit_code -eq 0) { 'passed' } else { 'failed' }); exit_code = $b.exit_code
    seconds = $b.seconds; failures = @(if ($b.exit_code -ne 0 -and $col.data) { $col.data.failures }); log = $b.log }
  Add-Collect $results.frontend_build $col
}
# --- summary ---------------------------------------------------------------------------------
$wall = [int]((Get-Date) - [datetime]::ParseExact($stamp, 'yyyyMMdd-HHmmss', $null)).TotalSeconds
$failed = @($results.Keys | Where-Object { $results[$_].status -eq 'failed' })
$ran = @($results.Keys | Where-Object { $results[$_].status -ne 'skipped' })
$overall = if ($failed.Count -gt 0) { 'failed' } elseif ($ran.Count -lt $results.Count) { 'passed_partial' } else { 'passed' }
$out = [ordered]@{ tree = $Path; branch = $branch; fingerprint = $fingerprint; head = $head; clean = $clean
  untracked_files = $untracked.Count; trace = $traceInfo; overall = $overall; failed_parts = $failed; wall_seconds = $wall; parts = $results }
if (-not $DryRun) { $out | ConvertTo-Json -Depth 6 | Set-Content -Path $summaryPath -Encoding utf8 }

foreach ($k in $results.Keys) { Write-Host ("{0,-16} {1}" -f $k, $results[$k].status) }
Write-Host "overall: $overall in ${wall}s"
Write-Host $(if ($DryRun) { 'dry-run: nothing was run, no summary written' } else { "summary: $summaryPath" })
exit $(if ($failed.Count -gt 0) { 1 } else { 0 })




