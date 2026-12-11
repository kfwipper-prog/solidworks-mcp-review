<#
One-step setup for the SolidWorks MCP server on Windows.

  powershell -ExecutionPolicy Bypass -File scripts\install.ps1

What it does:
  1. Installs the Python dependencies (requirements.txt) with the python you choose (-Python).
  2. Adds or updates the "solidworks" entry in Claude Desktop's claude_desktop_config.json,
     after saving a timestamped backup next to it. Other servers in the file are kept.
  3. Checks that the server imports and counts its tools.

Options:
  -Python <path>      python.exe to use (default: the first python on PATH)
  -ConfigPath <path>  config file (default: %APPDATA%\Claude\claude_desktop_config.json)
  -Name <name>        server name in the config (default: solidworks)
  -DryRun             show what would change; install and write nothing
  -SkipPip            do not run pip

Restart Claude Desktop afterwards, with SolidWorks open, and ask Claude to run self_test.
#>
param(
    [string]$Python = "",
    [string]$ConfigPath = "",
    [string]$Name = "solidworks",
    [switch]$DryRun,
    [switch]$SkipPip
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Server = Join-Path $Root "solidworks_mcp_server.py"

if (-not $Python) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($null -eq $cmd) { throw "No python on PATH. Pass -Python C:\path\to\python.exe" }
    $Python = $cmd.Source
}
if (-not (Test-Path $Python)) { throw "Python not found: $Python" }
if (-not $ConfigPath) { $ConfigPath = Join-Path $env:APPDATA "Claude\claude_desktop_config.json" }

Write-Host "Python : $Python"
Write-Host "Server : $Server"
Write-Host "Config : $ConfigPath"

# 1. dependencies
if (-not $SkipPip) {
    if ($DryRun) { Write-Host "[dry run] would run: $Python -m pip install -r requirements.txt" }
    else { & $Python -m pip install -r (Join-Path $Root "requirements.txt"); if ($LASTEXITCODE) { throw "pip failed" } }
}

# 2. Claude Desktop config (merged with Python's json module so nothing else in the file changes)
$merge = @'
import json, os, sys
path, name, py, server, dry = sys.argv[1:6]
cfg = {}
if os.path.exists(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read().strip()
    cfg = json.loads(text) if text else {}
servers = cfg.setdefault("mcpServers", {})
old = servers.get(name)
servers[name] = {"command": py, "args": [server]}
print("existing entry:", json.dumps(old) if old else "none")
print("new entry     :", json.dumps(servers[name]))
if dry == "1":
    print("[dry run] config not written")
else:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    if os.path.exists(path):
        import shutil, time
        backup = path + time.strftime(".%Y%m%d_%H%M%S.bak")
        shutil.copy2(path, backup)
        print("backup        :", backup)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    print("config written")
'@
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) "sw_mcp_merge.py"
Set-Content -Path $tmp -Value $merge -Encoding ascii
& $Python $tmp $ConfigPath $Name $Python $Server ($(if ($DryRun) { "1" } else { "0" }))
if ($LASTEXITCODE) { throw "config update failed" }
Remove-Item $tmp

# 3. import check
& $Python (Join-Path $Root "scripts\check_import.py")
if ($LASTEXITCODE) { throw "the server failed to import; see test_output\import_check.txt" }
Write-Host "Done. Restart Claude Desktop (SolidWorks open) and ask Claude to run self_test."
