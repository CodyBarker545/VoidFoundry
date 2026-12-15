<#
.SYNOPSIS
  Creates the vf-worker WSL2 distribution for Void Foundry agent sessions (Milestone C4).

.DESCRIPTION
  Operator-run. Imports a Linux root filesystem that the operator downloaded and verified,
  copies scripts/worker into it over stdin (no shared folder), runs setup.sh as root,
  restarts the distribution so /etc/wsl.conf (no Windows drives, no interop) takes effect,
  and prints the vf-check isolation report. Nothing here signs in a provider CLI.

.EXAMPLE
  .\scripts\worker\setup.ps1 -RootFs D:\Downloads\debian-rootfs.tar.gz -Sha256 <hash> `
      -InstallDir D:\SoftwareEng\VoidFoundryWorkspaces\wsl\vf-worker
#>
param(
  [Parameter(Mandatory)] [string] $RootFs,
  [Parameter(Mandatory)] [string] $Sha256,
  [Parameter(Mandatory)] [string] $InstallDir
)
$ErrorActionPreference = 'Stop'
$name = 'vf-worker'
$existing = (wsl.exe --list --quiet) -replace "`0", '' | Where-Object { $_ -eq $name }
if ($existing) { throw "$name already exists. Unregister it first if you want a fresh worker." }
$actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $RootFs).Hash
if ($actual -ne $Sha256.ToUpper()) { throw "Root filesystem hash mismatch: $actual" }
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
wsl.exe --import $name $InstallDir $RootFs --version 2
if ($LASTEXITCODE) { throw 'wsl --import failed' }
$src = $PSScriptRoot
tar.exe -C $src -cf - . | wsl.exe -d $name -u root --exec /bin/sh -c 'rm -rf /tmp/vf-setup && mkdir -p /tmp/vf-setup && tar -xf - -C /tmp/vf-setup'
if ($LASTEXITCODE) { throw 'copying setup files failed' }
wsl.exe -d $name -u root --exec /bin/bash -c "sed -i 's/\r$//' /tmp/vf-setup/setup.sh && bash /tmp/vf-setup/setup.sh && rm -rf /tmp/vf-setup"
if ($LASTEXITCODE) { throw 'setup.sh failed' }
wsl.exe --terminate $name
wsl.exe -d $name -u root --exec /opt/vf/bin/vf-check
