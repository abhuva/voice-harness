[CmdletBinding()]
param(
    [ValidateSet(443,10000)][int]$FunnelPort = 10000,
    [ValidateRange(1,65535)][int]$PrivatePort = 9443,
    [ValidateRange(1,65535)][int]$AppPort = 8789,
    [ValidateRange(1,65535)][int]$OperatorPort = 8790
)

$ErrorActionPreference = 'Stop'
if ($FunnelPort -eq $PrivatePort -or $PrivatePort -eq 443 -or $AppPort -eq $OperatorPort) {
    throw 'Use distinct public and private ports for Hannah Tasks and reserve 443 for standard HTTPS.'
}

$tailscale = (Get-Command tailscale.exe -CommandType Application -ErrorAction Stop).Source
$statusText = & $tailscale status --json
if ($LASTEXITCODE) { throw 'Could not read Tailscale status.' }
$status = $statusText | ConvertFrom-Json
$dnsName = ([string]$status.Self.DNSName).TrimEnd('.')
if ($status.BackendState -ne 'Running' -or $dnsName -notmatch '^[a-z0-9.-]+\.ts\.net$') {
    throw 'Hannah Tasks needs a connected Tailscale node with a valid HTTPS hostname.'
}

$serveText = & $tailscale serve status --json
if ($LASTEXITCODE) { throw 'Could not read Tailscale Serve and Funnel configuration.' }
$serve = $serveText | ConvertFrom-Json

function Test-HannahRoute {
    param([int]$Port, [int]$LocalPort, [bool]$Public)
    if (!$serve.TCP -or !$serve.TCP.PSObject.Properties[[string]$Port]) { return $false }
    $https = $serve.TCP.PSObject.Properties[[string]$Port].Value.HTTPS
    $hostPort = '{0}:{1}' -f $dnsName, $Port
    $web = @($serve.Web.PSObject.Properties | Where-Object { $_ -and $_.Name.EndsWith(":$Port") })
    if ($https -ne $true -or $web.Count -ne 1 -or $web[0].Name -ne $hostPort) {
        throw "Tailscale port $Port already serves another route. Choose a free port."
    }
    $handlers = $web[0].Value.Handlers
    $funnel = $serve.AllowFunnel -and $serve.AllowFunnel.PSObject.Properties[$hostPort].Value -eq $true
    $expectedHandlers = 1
    if ($Public -and $handlers.'/v1/hannah-alarms'.Proxy -eq 'http://127.0.0.1:8791/v1/hannah-alarms') {
        $expectedHandlers += 1
    }
    if (@($handlers.PSObject.Properties).Count -ne $expectedHandlers -or $handlers.'/'.Proxy -ne "http://127.0.0.1:$LocalPort" -or $funnel -ne $Public) {
        throw "Tailscale port $Port already serves another route. Choose a free port."
    }
    return $true
}

$privateExists = Test-HannahRoute $PrivatePort $OperatorPort $false
$publicExists = Test-HannahRoute $FunnelPort $AppPort $true
if (!$privateExists) {
    & $tailscale serve --bg "--https=$PrivatePort" "http://127.0.0.1:$OperatorPort"
    if ($LASTEXITCODE) { throw 'Could not publish the private Hannah Tasks listener.' }
}
if (!$publicExists) {
    & $tailscale funnel --bg "--https=$FunnelPort" "http://127.0.0.1:$AppPort"
    if ($LASTEXITCODE) { throw 'Could not publish the Hannah Tasks Funnel.' }
}

'Monitor HTTPS origin: https://{0}:{1}' -f $dnsName, $PrivatePort
$appOrigin = if ($FunnelPort -eq 443) { "https://$dnsName" } else { 'https://{0}:{1}' -f $dnsName, $FunnelPort }
"Kindroid HTTPS endpoint: $appOrigin/v1/hannah-tasks"
