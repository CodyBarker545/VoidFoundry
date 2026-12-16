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
#>
param(
  [string] $Path = (Split-Path -Parent $PSScriptRoot),
  [int] $Workers = 4,
  [string] $Workspaces = 'D:\SoftwareEng\VoidFoundryWorkspaces',
  [string] $Python = '',
  [switch] $SkipBackend,
  [switch] $SkipFrontend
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

function Run-Part([string] $name, [string] $exe, [string] $argLine) {
  $log = Join-Path $runs "$base.$name.log"
  $t0 = Get-Date
  $p = Start-Process -FilePath $exe -ArgumentList $argLine -WorkingDirectory $Path -NoNewWindow -PassThru `
    -RedirectStandardOutput $log -RedirectStandardError "$log.err"
  $null = $p.Handle
  $p.WaitForExit()
  $text = Strip ((Get-Content -LiteralPath $log -Raw -ErrorAction SilentlyContinue) + "`n" + (Get-Content -LiteralPath "$log.err" -Raw -ErrorAction SilentlyContinue))
  [pscustomobject]@{ name = $name; exit_code = $p.ExitCode; seconds = [int]((Get-Date) - $t0).TotalSeconds; log = $log; text = $text }
}

$results = [ordered]@{}
function Skipped($name) { [ordered]@{ status = 'skipped' } }

# --- backend ---------------------------------------------------------------------------------
if ($SkipBackend) { $results.backend = Skipped; $results.alembic_heads = Skipped } else {
  $r = Run-Part 'backend' $Python "-m pytest backend/tests -q -n $Workers -p no:cacheprovider -rfE"
  $failures = @($r.text -split "`r?`n" | Where-Object { $_ -match '^(FAILED|ERROR) ' } | ForEach-Object { $_.Trim() })
  $counts = [ordered]@{}
  $summary = ($r.text -split "`r?`n" | Where-Object { $_ -match '\d+ (passed|failed|error)' } | Select-Object -Last 1)
  if ($summary) { foreach ($m in [regex]::Matches($summary, '(\d+) (passed|failed|skipped|errors?|xfailed|xpassed|warnings?)')) { $counts[$m.Groups[2].Value] = [int]$m.Groups[1].Value } }
  $results.backend = [ordered]@{ status = $(if ($r.exit_code -eq 0) { 'passed' } else { 'failed' }); exit_code = $r.exit_code
    seconds = $r.seconds; counts = $counts; failures = $failures; log = $r.log }

  $a = Run-Part 'alembic' $Python '-m alembic heads'
  $heads = @($a.text -split "`r?`n" | Where-Object { $_ -match '\(head\)' } | ForEach-Object { $_.Trim() })
  $ok = ($a.exit_code -eq 0) -and ($heads.Count -eq 1)
  $results.alembic_heads = [ordered]@{ status = $(if ($ok) { 'passed' } else { 'failed' }); exit_code = $a.exit_code
    seconds = $a.seconds; head_count = $heads.Count; heads = $heads; log = $a.log }
}

# --- frontend --------------------------------------------------------------------------------
if ($SkipFrontend) { $results.frontend_tests = Skipped; $results.frontend_build = Skipped } else {
  $npm = (Get-Command npm.cmd -CommandType Application | Select-Object -First 1).Source
  $t = Run-Part 'frontend-tests' $env:ComSpec "/c `"`"$npm`" test --prefix frontend`""
  $counts = [ordered]@{}
  foreach ($line in ($t.text -split "`r?`n" | Where-Object { $_ -match '^\s*(Test Files|Tests)\s' })) {
    $key = ($line -replace '^\s*(Test Files|Tests)\s.*$', '$1').ToLowerInvariant().Replace(' ', '_')
    foreach ($m in [regex]::Matches($line, '(\d+) (passed|failed|skipped)')) { $counts["$key.$($m.Groups[2].Value)"] = [int]$m.Groups[1].Value }
  }
  $tf = @($t.text -split "`r?`n" | Where-Object { $_ -match '^\s*(FAIL|Ã—|âœ—)\s' } | ForEach-Object { $_.Trim() } | Select-Object -First 50)
  $results.frontend_tests = [ordered]@{ status = $(if ($t.exit_code -eq 0) { 'passed' } else { 'failed' }); exit_code = $t.exit_code
    seconds = $t.seconds; counts = $counts; failures = $tf; log = $t.log }

  $b = Run-Part 'frontend-build' $env:ComSpec "/c `"`"$npm`" run build --prefix frontend`""
  $bf = @($b.text -split "`r?`n" | Where-Object { $_ -match 'error' } | ForEach-Object { $_.Trim() } | Select-Object -First 20)
  $results.frontend_build = [ordered]@{ status = $(if ($b.exit_code -eq 0) { 'passed' } else { 'failed' }); exit_code = $b.exit_code
    seconds = $b.seconds; failures = @(if ($b.exit_code -eq 0) { } else { $bf }); log = $b.log }
}

# --- summary ---------------------------------------------------------------------------------
$wall = [int]((Get-Date) - [datetime]::ParseExact($stamp, 'yyyyMMdd-HHmmss', $null)).TotalSeconds
$failed = @($results.Keys | Where-Object { $results[$_].status -eq 'failed' })
$ran = @($results.Keys | Where-Object { $results[$_].status -ne 'skipped' })
$overall = if ($failed.Count -gt 0) { 'failed' } elseif ($ran.Count -lt $results.Count) { 'passed_partial' } else { 'passed' }
$out = [ordered]@{ tree = $Path; branch = $branch; fingerprint = $fingerprint; head = $head; clean = $clean
  untracked_files = $untracked.Count; overall = $overall; failed_parts = $failed; wall_seconds = $wall; parts = $results }
$out | ConvertTo-Json -Depth 6 | Set-Content -Path $summaryPath -Encoding utf8

foreach ($k in $results.Keys) { Write-Host ("{0,-16} {1}" -f $k, $results[$k].status) }
Write-Host "overall: $overall in ${wall}s"
Write-Host "summary: $summaryPath"
exit $(if ($failed.Count -gt 0) { 1 } else { 0 })
