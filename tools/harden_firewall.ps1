# agent-bridge restricted inbound firewall rule (Windows)
#
# Allow only: Private / Domain profiles, one explicit LAN IP, restricted remote
# addresses, one local TCP port and the packaged Python program. Dry-run by default.
# Usage:
#     powershell -NoProfile -ExecutionPolicy Bypass -File tools\harden_firewall.ps1
#     powershell -NoProfile -ExecutionPolicy Bypass -File tools\harden_firewall.ps1 -Apply

param(
    [int]$Port = 0,
    [string]$LocalAddress = "",
    [string[]]$RemoteCidr = @("LocalSubnet"),
    [string]$Program = "",
    [switch]$Apply
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

function Fail([string]$Message) {
    Write-Host "[failed] $Message"
    exit 1
}

if ($Port -le 0) {
    $cfgPath = Join-Path $root "config.json"
    if (Test-Path -LiteralPath $cfgPath) {
        try {
            $cfg = Get-Content -LiteralPath $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($cfg.web_port) { $Port = [int]$cfg.web_port }
        } catch { }
    }
    if ($Port -le 0) { $Port = 8196 }
}
if ($Port -lt 1 -or $Port -gt 65535) { Fail "Port must be 1..65535." }

if (-not $Program) {
    $Program = Join-Path $root "runtime\python.exe"
}
if (-not (Test-Path -LiteralPath $Program -PathType Leaf)) {
    Fail "Program not found: $Program (pass the packaged runtime\python.exe path)."
}
$Program = (Resolve-Path -LiteralPath $Program).Path

if (-not $LocalAddress) {
    $ip = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
          Where-Object {
              $_.IPAddress -match '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)' -and
              $_.IPAddress -notlike "169.254.*"
          } |
          Sort-Object InterfaceMetric |
          Select-Object -First 1
    if ($ip) { $LocalAddress = $ip.IPAddress }
}
if (-not $LocalAddress) {
    Fail "No private LAN IPv4 detected; pass -LocalAddress explicitly (never use a public/Radmin address as a wildcard)."
}
$parsedLocal = $null
if (-not [System.Net.IPAddress]::TryParse($LocalAddress, [ref]$parsedLocal)) {
    Fail "LocalAddress is not a valid IP address: $LocalAddress"
}
if ($parsedLocal.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork) {
    Fail "LocalAddress must be an IPv4 address."
}
if (-not $RemoteCidr -or $RemoteCidr.Count -eq 0) { Fail "RemoteCidr must not be empty." }
foreach ($cidr in $RemoteCidr) {
    $value = [string]$cidr
    if ($value -eq "LocalSubnet") { continue }
    if ($value -notmatch '^(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?:/[0-9]{1,2})?$') {
        Fail "Unsupported RemoteCidr entry: $value (use LocalSubnet, an IPv4 address, or an IPv4 CIDR)."
    }
}
$ruleName = "agent-bridge panel $Port (restricted)"

Write-Host "agent-bridge firewall rule"
Write-Host "  Port: $Port"
Write-Host "  Local address: $LocalAddress"
Write-Host "  Program: $Program"
Write-Host "  Remote CIDRs: $($RemoteCidr -join ', ')"
Write-Host "  Profiles: Private, Domain"
Write-Host ""

$params = @{
    DisplayName   = $ruleName
    Direction     = "Inbound"
    Action        = "Allow"
    Protocol      = "TCP"
    LocalPort     = $Port
    LocalAddress  = $LocalAddress
    RemoteAddress = $RemoteCidr
    Program       = $Program
    Profile       = @("Private", "Domain")
}

if (-not $Apply) {
    Write-Host "[dry-run] New-NetFirewallRule parameters:"
    $params.GetEnumerator() | Sort-Object Name | ForEach-Object {
        Write-Host ("  {0} = {1}" -f $_.Key, ($_.Value -join ", "))
    }
    Write-Host ""
    Write-Host "To apply, run in an elevated PowerShell:"
    Write-Host "  powershell -NoProfile -ExecutionPolicy Bypass -File tools\harden_firewall.ps1 -Apply"
    exit 0
}

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
$admin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Fail "Administrator PowerShell is required to change firewall rules." }

$tempName = "$ruleName [$([guid]::NewGuid().ToString('N').Substring(0,8))]"
$createParams = $params.Clone()
$createParams.DisplayName = $tempName
try {
    # Create first, then remove old duplicates and rename, so a failed creation
    # never leaves the machine without its existing rule.
    $newRule = New-NetFirewallRule @createParams -ErrorAction Stop
    $oldRules = @(Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue |
                  Where-Object { $_.Name -ne $newRule.Name })
    foreach ($old in $oldRules) { Remove-NetFirewallRule -Name $old.Name -ErrorAction Stop }
    Set-NetFirewallRule -Name $newRule.Name -NewDisplayName $ruleName -ErrorAction Stop
} catch {
    Fail "Firewall rule update failed: $($_.Exception.Message)"
}
Write-Host "[done] rule created: $ruleName"
Write-Host "Review older broad rules manually, for example:"
Write-Host "  Get-NetFirewallRule -DisplayName 'agent-bridge panel *' | Format-Table DisplayName,Enabled,Profile"
