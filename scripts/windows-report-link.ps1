[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string] $Record,

    [string] $DocumentConfig,

    [ValidateRange(1024, 65535)]
    [int] $ListenPort = 8765
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

$ListenAddress = '127.0.0.1'
$MaximumRequestBytes = 8192
$ReadTimeoutMilliseconds = 3000

function Stop-WithError {
    param([string] $Message)

    [Console]::Error.WriteLine("windows-report-link: $Message")
    exit 2
}

function Get-ApprovedRecord {
    param([string] $RecordPath)

    try {
        $item = Get-Item -LiteralPath $RecordPath -Force
        if ($item.PSIsContainer) {
            throw 'record path is not a file'
        }
        if ($item.PSObject.Properties.Name -contains 'LinkType' -and
            -not [string]::IsNullOrEmpty([string] $item.LinkType)) {
            throw 'record path must not be a link'
        }
        $raw = [IO.File]::ReadAllText($item.FullName, [Text.Encoding]::UTF8)
        $value = ConvertFrom-Json -InputObject $raw
    }
    catch {
        throw "cannot read approved record: $($_.Exception.Message)"
    }

    if ($null -eq $value -or $value -is [Array]) {
        throw 'approved record must be one JSON object'
    }

    $requiredNames = @('id', 'ssh_alias', 'path', 'line', 'column')
    $actualNames = @($value.PSObject.Properties.Name | Sort-Object)
    $expectedNames = @($requiredNames | Sort-Object)
    if ([string]::Join(',', $actualNames) -cne [string]::Join(',', $expectedNames)) {
        throw 'approved record has unexpected or missing fields'
    }
    if ($value.id -isnot [string] -or $value.id -cnotmatch '^[0-9a-f]{16}$') {
        throw 'id must be exactly 16 lowercase hexadecimal characters'
    }
    if ($value.ssh_alias -isnot [string] -or
        $value.ssh_alias -cnotmatch '^(?:[A-Za-z0-9][A-Za-z0-9._-]*@)?[A-Za-z0-9][A-Za-z0-9._-]*$') {
        throw 'ssh_alias is invalid'
    }
    if ($value.path -isnot [string] -or
        $value.path -notmatch '^/[^\x00-\x1f\x7f]*\.md$' -or
        $value.path.Contains('/../') -or $value.path.EndsWith('/..') -or
        $value.path.Contains('/./') -or $value.path.EndsWith('/.')) {
        throw 'path must be an absolute Linux Markdown path without dot segments'
    }
    if (($value.line -isnot [int] -and $value.line -isnot [long]) -or
        $value.line -lt 1 -or $value.line -gt 2147483647) {
        throw 'line must be a positive 32-bit integer'
    }
    if (($value.column -isnot [int] -and $value.column -isnot [long]) -or
        $value.column -lt 1 -or $value.column -gt 2147483647) {
        throw 'column must be a positive 32-bit integer'
    }

    return [PSCustomObject]@{
        Id = [string] $value.id
        SshAlias = [string] $value.ssh_alias
        Path = [string] $value.path
        Line = [int] $value.line
        Column = [int] $value.column
    }
}

function Get-CodeExecutable {
    $candidates = @()
    if ($env:LOCALAPPDATA) {
        $candidates += Join-Path $env:LOCALAPPDATA 'Programs\Microsoft VS Code\Code.exe'
    }
    if ($env:ProgramFiles) {
        $candidates += Join-Path $env:ProgramFiles 'Microsoft VS Code\Code.exe'
    }
    if (${env:ProgramFiles(x86)}) {
        $candidates += Join-Path ${env:ProgramFiles(x86)} 'Microsoft VS Code\Code.exe'
    }

    $command = Get-Command 'Code.exe' -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -ne $command) {
        $candidates += $command.Source
    }

    foreach ($candidate in $candidates) {
        if ([string]::IsNullOrWhiteSpace($candidate)) {
            continue
        }
        try {
            $fullPath = [IO.Path]::GetFullPath($candidate)
            if ([IO.Path]::GetFileName($fullPath) -cne 'Code.exe') {
                continue
            }
            $item = Get-Item -LiteralPath $fullPath -Force
            $isLink = $item.PSObject.Properties.Name -contains 'LinkType' -and
                -not [string]::IsNullOrEmpty([string] $item.LinkType)
            if (-not $item.PSIsContainer -and -not $isLink) {
                return $item.FullName
            }
        }
        catch {
            continue
        }
    }
    throw 'Code.exe was not found in a supported location'
}

function Test-WindowsPathComponent {
    param([string] $Component)

    if ([string]::IsNullOrEmpty($Component) -or
        $Component -in @('.', '..') -or
        $Component -match '[\x00-\x1f\x7f-\x9f<>:"/\\|?*]' -or
        $Component.EndsWith('.') -or $Component.EndsWith(' ') -or
        $Component -match '^(?i:CON|PRN|AUX|NUL|COM[1-9\u00B9\u00B2\u00B3]|LPT[1-9\u00B9\u00B2\u00B3])(?:\..*)?$') {
        return $false
    }
    return $true
}

function Get-DocumentConfiguration {
    param([string] $ConfigPath)

    if ([string]::IsNullOrEmpty($ConfigPath)) {
        return $null
    }
    try {
        $item = Get-Item -LiteralPath $ConfigPath -Force
        if ($item.PSIsContainer) {
            throw 'document config path is not a file'
        }
        if ($item.PSObject.Properties.Name -contains 'LinkType' -and
            -not [string]::IsNullOrEmpty([string] $item.LinkType)) {
            throw 'document config path must not be a link'
        }
        $raw = [IO.File]::ReadAllText($item.FullName, [Text.Encoding]::UTF8)
        $value = ConvertFrom-Json -InputObject $raw
    }
    catch {
        throw "cannot read document config: $($_.Exception.Message)"
    }
    if ($null -eq $value -or $value -is [Array]) {
        throw 'document config must be one JSON object'
    }
    $actualNames = @($value.PSObject.Properties.Name | Sort-Object)
    if ([string]::Join(',', $actualNames) -cne 'registry,share') {
        throw 'document config has unexpected or missing fields'
    }
    if ($value.registry -isnot [string] -or [string]::IsNullOrWhiteSpace($value.registry)) {
        throw 'document registry is invalid'
    }
    if ($value.registry -match '[\x00-\x1f\x7f-\x9f<>"|?*]' -or
        $value.registry.Contains('/../') -or $value.registry.EndsWith('/..') -or
        $value.registry.Contains('/./') -or $value.registry.EndsWith('/.') -or
        $value.registry.Contains('\..\') -or $value.registry.EndsWith('\..') -or
        $value.registry.Contains('\.\') -or $value.registry.EndsWith('\.')) {
        throw 'document registry path is invalid'
    }
    if ($value.share -isnot [string] -or
        $value.share -cnotmatch '^\\\\[A-Za-z0-9][A-Za-z0-9._-]*\\[^\\]+$') {
        throw 'document share must be an exact UNC share root'
    }
    $separator = [char] 92
    $shareName = $value.share.Substring($value.share.LastIndexOf($separator) + 1)
    if (-not (Test-WindowsPathComponent -Component $shareName)) {
        throw 'document share name is invalid'
    }
    return [PSCustomObject]@{
        Registry = [string] $value.registry
        Share = [string] $value.share
    }
}

function Get-ApprovedDocument {
    param(
        [PSCustomObject] $Configuration,
        [string] $RequestedId
    )

    $recordPath = Join-Path $Configuration.Registry ($RequestedId + '.json')
    try {
        $item = Get-Item -LiteralPath $recordPath -Force
        if ($item.PSIsContainer) {
            throw 'document record is not a file'
        }
        if ($item.PSObject.Properties.Name -contains 'LinkType' -and
            -not [string]::IsNullOrEmpty([string] $item.LinkType)) {
            throw 'document record must not be a link'
        }
        $raw = [IO.File]::ReadAllText($item.FullName, [Text.Encoding]::UTF8)
        $value = ConvertFrom-Json -InputObject $raw
    }
    catch {
        throw "cannot read approved document record: $($_.Exception.Message)"
    }
    if ($null -eq $value -or $value -is [Array]) {
        throw 'approved document record must be one JSON object'
    }
    $actualNames = @($value.PSObject.Properties.Name | Sort-Object)
    if ([string]::Join(',', $actualNames) -cne 'id,unc_path') {
        throw 'approved document record has unexpected or missing fields'
    }
    if ($value.id -isnot [string] -or $value.id -cne $RequestedId) {
        throw 'approved document id does not match the request'
    }
    if ($value.unc_path -isnot [string]) {
        throw 'approved document path is invalid'
    }
    $separator = [char] 92
    $sharePrefix = $Configuration.Share + $separator
    if (-not $value.unc_path.StartsWith($sharePrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'approved document path is outside the configured share'
    }
    $relativePath = $value.unc_path.Substring($sharePrefix.Length)
    $components = @($relativePath.Split($separator))
    if ($components.Count -eq 0 -or
        @($components | Where-Object { -not (Test-WindowsPathComponent -Component $_) }).Count -ne 0) {
        throw 'approved document path has an invalid component'
    }
    $extension = [IO.Path]::GetExtension($components[-1])
    if ($extension -notin @('.pdf', '.doc', '.docx', '.ppt', '.pptx')) {
        throw 'approved document extension is unsupported'
    }
    return [string] $value.unc_path
}

function Send-HttpResponse {
    param(
        [IO.Stream] $Stream,
        [int] $StatusCode,
        [string] $Reason,
        [string] $Body
    )

    $bodyBytes = [Text.Encoding]::UTF8.GetBytes($Body)
    $header = "HTTP/1.1 $StatusCode $Reason`r`n" +
        "Content-Type: text/plain; charset=utf-8`r`n" +
        "Content-Length: $($bodyBytes.Length)`r`n" +
        "Cache-Control: no-store`r`n" +
        "X-Content-Type-Options: nosniff`r`n" +
        "Content-Security-Policy: default-src 'none'; frame-ancestors 'none'`r`n" +
        "Connection: close`r`n`r`n"
    $headerBytes = [Text.Encoding]::ASCII.GetBytes($header)
    $Stream.Write($headerBytes, 0, $headerBytes.Length)
    $Stream.Write($bodyBytes, 0, $bodyBytes.Length)
    $Stream.Flush()
}

function Read-HttpRequest {
    param([Net.Sockets.TcpClient] $Client)

    $Client.ReceiveTimeout = $ReadTimeoutMilliseconds
    $stream = $Client.GetStream()
    $buffer = New-Object byte[] 1024
    $request = New-Object IO.MemoryStream
    try {
        while ($request.Length -lt $MaximumRequestBytes) {
            $count = $stream.Read($buffer, 0, $buffer.Length)
            if ($count -le 0) {
                break
            }
            $request.Write($buffer, 0, $count)
            $bytes = $request.ToArray()
            if ($bytes.Length -ge 4 -and
                $bytes[$bytes.Length - 4] -eq 13 -and
                $bytes[$bytes.Length - 3] -eq 10 -and
                $bytes[$bytes.Length - 2] -eq 13 -and
                $bytes[$bytes.Length - 1] -eq 10) {
                return ,@($stream, $bytes)
            }
        }
        throw 'request headers are incomplete or too large'
    }
    catch [IO.IOException] {
        throw 'request read timed out or failed'
    }
    finally {
        $request.Dispose()
    }
}

function Get-ApprovedRequestId {
    param(
        [byte[]] $Bytes,
        [string] $ApprovedId,
        [bool] $DocumentsEnabled
    )

    if (@($Bytes | Where-Object { $_ -gt 127 }).Count -ne 0) {
        return $null
    }
    $text = [Text.Encoding]::ASCII.GetString($Bytes)
    $lines = $text.Substring(0, $text.Length - 4).Split(@("`r`n"), [StringSplitOptions]::None)
    if ($lines.Count -lt 2 -or $lines[0] -cnotmatch '^GET /r/([0-9a-f]{16}) HTTP/1[.]1$') {
        return $null
    }
    $requestedId = $Matches[1]
    if ($requestedId -cne $ApprovedId -and -not $DocumentsEnabled) {
        return $null
    }

    $headers = @{}
    foreach ($line in $lines[1..($lines.Count - 1)]) {
        $separator = $line.IndexOf(':')
        if ($separator -le 0) {
            return $null
        }
        $name = $line.Substring(0, $separator).Trim()
        $value = $line.Substring($separator + 1).Trim()
        if ($headers.ContainsKey($name)) {
            return $null
        }
        $headers.Add($name, $value)
    }

    if (-not $headers.ContainsKey('Host') -or $headers['Host'] -cne "$ListenAddress`:$ListenPort") {
        return $null
    }
    if (-not $headers.ContainsKey('Sec-Fetch-Site') -or $headers['Sec-Fetch-Site'] -cne 'none') {
        return $null
    }
    if (-not $headers.ContainsKey('Sec-Fetch-Mode') -or $headers['Sec-Fetch-Mode'] -cne 'navigate') {
        return $null
    }
    if (-not $headers.ContainsKey('Sec-Fetch-Dest') -or $headers['Sec-Fetch-Dest'] -cne 'document') {
        return $null
    }
    if (-not $headers.ContainsKey('Sec-Fetch-User') -or $headers['Sec-Fetch-User'] -cne '?1') {
        return $null
    }
    foreach ($blocked in @('Content-Length', 'Transfer-Encoding', 'Origin', 'Referer', 'Purpose', 'Sec-Purpose')) {
        if ($headers.ContainsKey($blocked)) {
            return $null
        }
    }
    return $requestedId
}

try {
    $approved = Get-ApprovedRecord -RecordPath $Record
    $codeExecutable = Get-CodeExecutable
    if ([string]::IsNullOrEmpty($DocumentConfig)) {
        $candidateConfig = Join-Path ([IO.Path]::GetDirectoryName(
            [IO.Path]::GetFullPath($Record))) 'documents.json'
        if (Test-Path -LiteralPath $candidateConfig -PathType Leaf) {
            $DocumentConfig = $candidateConfig
        }
    }
    $documentConfiguration = Get-DocumentConfiguration -ConfigPath $DocumentConfig
}
catch {
    Stop-WithError $_.Exception.Message
}

$listener = New-Object Net.Sockets.TcpListener ([Net.IPAddress]::Loopback, $ListenPort)
try {
    $listener.Start(8)
    [Console]::WriteLine("Windows report link is ready: http://$ListenAddress`:$ListenPort/r/$($approved.Id)")
    [Console]::WriteLine('Press Ctrl+C to stop.')

    while ($true) {
        # An idle synchronous accept keeps console Ctrl+C from stopping the pipeline.
        if (-not $listener.Pending()) {
            Start-Sleep -Milliseconds 150
            continue
        }
        $client = $listener.AcceptTcpClient()
        try {
            $remote = $client.Client.RemoteEndPoint
            if ($null -eq $remote -or -not [Net.IPAddress]::IsLoopback($remote.Address)) {
                continue
            }
            $result = Read-HttpRequest -Client $client
            $stream = $result[0]
            $requestBytes = [byte[]] $result[1]
            $requestedId = Get-ApprovedRequestId -Bytes $requestBytes -ApprovedId $approved.Id -DocumentsEnabled ($null -ne $documentConfiguration)
            if ($null -eq $requestedId) {
                Send-HttpResponse -Stream $stream -StatusCode 404 -Reason 'Not Found' -Body 'Not found.'
                continue
            }

            if ($requestedId -cne $approved.Id) {
                try {
                    # Request validation must finish before any document registry or share access.
                    $documentPath = Get-ApprovedDocument -Configuration $documentConfiguration -RequestedId $requestedId
                    $document = Get-Item -LiteralPath $documentPath -Force
                    if ($document.PSIsContainer) {
                        throw 'approved document path is not a file'
                    }
                    Invoke-Item -LiteralPath $document.FullName
                }
                catch {
                    Send-HttpResponse -Stream $stream -StatusCode 500 -Reason 'Internal Server Error' -Body 'The approved document could not be opened.'
                    continue
                }
                Send-HttpResponse -Stream $stream -StatusCode 200 -Reason 'OK' -Body 'The approved document was sent to its default Windows application. You may close this tab.'
                continue
            }

            $remoteName = 'ssh-remote+' + $approved.SshAlias
            $gotoTarget = $approved.Path + ':' + $approved.Line + ':' + $approved.Column
            $global:LASTEXITCODE = 0
            & $codeExecutable '--remote' $remoteName '--goto' $gotoTarget
            if ($LASTEXITCODE -ne 0) {
                Send-HttpResponse -Stream $stream -StatusCode 500 -Reason 'Internal Server Error' -Body 'VS Code could not open the approved report.'
                continue
            }
            Send-HttpResponse -Stream $stream -StatusCode 200 -Reason 'OK' -Body 'The approved report was sent to VS Code. You may close this tab.'
        }
        catch {
            try {
                if ($null -ne $client -and $client.Connected) {
                    Send-HttpResponse -Stream $client.GetStream() -StatusCode 400 -Reason 'Bad Request' -Body 'Request rejected.'
                }
            }
            catch {
                # The peer may already have closed the connection.
            }
        }
        finally {
            $client.Close()
        }
    }
}
finally {
    $listener.Stop()
}
