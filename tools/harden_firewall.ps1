# agent-bridge restricted inbound firewall rule (Windows)
#
# Allows only: Private / Domain profiles, local LAN IP, remote LAN CIDRs, TCP port.
# Creates this restricted rule; older broad rules are only reported and must be
# reviewed/removed manually. Default is dry-run; add -Apply (in an elevated
# PowerShell) to create the rule.
#
# Usage:
#     powershell -NoProfile -ExecutionPolicy Bypass -File tools\harden_firewall.ps1
#     powershell -NoProfile -ExecutionPolicy Bypass -File tools\harden_firewall.ps1 -Apply

param(
    [int]$Port = 0,
    [string]$LocalAddress = "",
    [string[]]$RemoteCidr = @("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"),
    [switch]$Apply
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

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

if (-not $LocalAddress) {
    # Prefer RFC1918; never auto-pick public / Radmin-style 26.x addresses.
    $ip = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
          Where-Object {
              $_.IPAddress -match '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)' -and
              $_.IPAddress -notlike "169.254.*"
          } |
          Sort-Object InterfaceMetric |
          Select-Object -First 1
    if ($ip) {
        $LocalAddress = $ip.IPAddress
    } else {
        Write-Host "[warn] no RFC1918 IPv4 found; pass -LocalAddress explicitly (do not use Radmin/public IPs)."
    }
}

$ruleName = "agent-bridge panel $Port (restricted)"

Write-Host "agent-bridge firewall rule"
Write-Host "  Port: $Port"
Write-Host "  Local address: $(if ($LocalAddress) { $LocalAddress } else { '(not detected; pass -LocalAddress)' })"
Write-Host "  Remote CIDRs: $($RemoteCidr -join ', ')"
Write-Host "  Profiles: Private, Domain"
Write-Host ""

$params = @{
    DisplayName   = $ruleName
    Direction     = "Inbound"
    Action        = "Allow"
    Protocol      = "TCP"
    LocalPort     = $Port
    Profile       = @("Private", "Domain")
    RemoteAddress = $RemoteCidr
}
if ($LocalAddress) { $params["LocalAddress"] = $LocalAddress }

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
if (-not $admin) {
    Write-Host "[failed] Administrator PowerShell is required to change firewall rules."
    exit 1
}

Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue |
    Remove-NetFirewallRule -ErrorAction SilentlyContinue
New-NetFirewallRule @params | Out-Null
Write-Host "[done] rule created: $ruleName"
Write-Host "Review older broad rules manually, for example:"
Write-Host "  Get-NetFirewallRule -DisplayName 'agent-bridge panel *' | Format-Table DisplayName,Enabled,Profile"
