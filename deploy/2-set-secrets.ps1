[CmdletBinding()]
param([switch]$Apply)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'config.ps1')

function Add-SecretVersion([string]$SecretName, [Security.SecureString]$Value) {
    # Write the exact UTF-8 bytes to stdin. PS 5.1's normal pipe adds a newline.
    if ($ProjectId -notmatch '^[a-z][a-z0-9-]+$' -or $SecretName -notmatch '^[A-Z][A-Z0-9_]+$') {
        throw 'Identificadores invalidos para Secret Manager.'
    }
    $sdk = Get-Command gcloud -CommandType Application -ErrorAction Stop | Select-Object -First 1
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.UseShellExecute = $false
    $start.RedirectStandardInput = $true
    $start.CreateNoWindow = $true
    $command = "secrets versions add $SecretName --data-file=- --project=$ProjectId --quiet --verbosity=error"
    if ($sdk.Source -match '\.(cmd|bat)$') {
        $start.FileName = $env:ComSpec
        $start.Arguments = '/d /s /c ""' + $sdk.Source + '" ' + $command + '"'
    } else {
        $start.FileName = $sdk.Source
        $start.Arguments = $command
    }

    $handle = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Value)
    $bytes = $null
    $process = $null
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes([Runtime.InteropServices.Marshal]::PtrToStringBSTR($handle))
        $process = [Diagnostics.Process]::Start($start)
        $inputStream = $process.StandardInput.BaseStream
        try {
            $inputStream.Write($bytes, 0, $bytes.Length)
        } finally {
            $inputStream.Close()
        }
        $process.WaitForExit()
        if ($process.ExitCode -ne 0) { throw "No se pudo agregar la version de $SecretName." }
    } finally {
        if ($process) { $process.Dispose() }
        if ($bytes) { [Array]::Clear($bytes, 0, $bytes.Length) }
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($handle)
    }
}

foreach ($secret in $RequiredSecrets + $OptionalSecrets) {
    if (-not $Apply) {
        Write-Host "# $secret - Read-Host -AsSecureString"
        Ensure-DeployResource -Probe @('secrets', 'describe', $secret, '--format=value(name)') -Create @(
            'secrets', 'create', $secret, '--replication-policy=automatic'
        )
        Invoke-DeployGcloud @('secrets', 'versions', 'add', $secret, '--data-file=-')
        continue
    }
    $isOptional = $secret -in $OptionalSecrets
    $prompt = if ($isOptional) { "$secret (Enter para omitir)" } else { $secret }
    $value = Read-Host -Prompt $prompt -AsSecureString
    while (-not $value.Length -and -not $isOptional) {
        $value.Dispose()
        $value = Read-Host -Prompt $prompt -AsSecureString
    }
    try {
        if (-not $value.Length) { continue }
        $probe = @('secrets', 'describe', $secret, '--format=value(name)')
        if (-not (Read-DeployGcloud $probe)) {
            Invoke-DeployGcloud @('secrets', 'create', $secret, '--replication-policy=automatic')
        }
        Invoke-DeployGcloud @(
            'secrets', 'add-iam-policy-binding', $secret, "--member=serviceAccount:$RuntimeAccount",
            '--role=roles/secretmanager.secretAccessor'
        )
        Add-SecretVersion $secret $value
    } finally {
        $value.Dispose()
    }
}
