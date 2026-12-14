[CmdletBinding()]
param([switch]$Apply)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'config.ps1')
Assert-PhotoBucket

$publicEnv = [ordered]@{
    APP_ENV = 'production'
    MONGO_DB_NAME = 'miski_wasi'
    FIREBASE_STORAGE_BUCKET = $PhotoBucket
    CORS_ORIGINS = "https://$HostingDomain,https://$HostingAlias"
    MENU_AI_FAKE = 'false'
    PAYMENTS_MODE = 'demo'
    WEB_PUSH_PUBLIC_KEY = ''
    WEB_PUSH_SUBJECT = 'mailto:miskiwasirestaurant@gmail.com'
    ADMIN_NOTIFY_EMAIL = 'miskiwasirestaurant@gmail.com'
    LEGAL_BUSINESS_NAME = 'CARDENAS GAYOSO WALTER OMAR'
    LEGAL_TRADE_NAME = 'Miski Wasi'
    LEGAL_RUC = '10077643210'
    LEGAL_ADDRESS = "Calle 1 Oeste 057, San Isidro, Lima, Per$([char]0x00FA)"
    LEGAL_CONTACT_EMAIL = 'miskiwasirestaurant@gmail.com'
    LEGAL_PHONE = '945 549 251'
    COMPLAINTS_NOTIFY_EMAIL = 'miskiwasirestaurant@gmail.com'
}
$overrides = @(
    'MONGO_DB_NAME', 'CORS_ORIGINS', 'WEB_PUSH_PUBLIC_KEY', 'WEB_PUSH_SUBJECT', 'ADMIN_NOTIFY_EMAIL',
    'MONGO_SERVER_SELECTION_TIMEOUT_MS', 'MONGO_CONNECT_TIMEOUT_MS', 'MONGO_SOCKET_TIMEOUT_MS',
    'LEGAL_BUSINESS_NAME', 'LEGAL_TRADE_NAME', 'LEGAL_RUC', 'LEGAL_ADDRESS', 'LEGAL_CONTACT_EMAIL',
    'LEGAL_PHONE', 'COMPLAINTS_NOTIFY_EMAIL', 'SMTP_HOST', 'SMTP_PORT', 'EMAIL_FROM_NAME',
    'OPENAI_MENU_MODEL', 'OPENAI_TRANSCRIBE_MODEL', 'OPENAI_IMAGE_MODEL', 'GEMINI_MENU_MODEL', 'GEMINI_IMAGE_MODEL'
)
foreach ($name in $overrides) {
    $value = [Environment]::GetEnvironmentVariable($name)
    if ($null -ne $value) { $publicEnv[$name] = $value }
}

$mounts = @()
foreach ($secret in $RequiredSecrets + $OptionalSecrets) {
    $query = @('secrets', 'versions', 'describe', 'latest', "--secret=$secret", '--format=value(name,state)')
    if (-not $Apply) {
        Invoke-DeployGcloud $query
        if ($secret -in $RequiredSecrets) { $mounts += "$secret=${secret}:VERSION" }
        continue
    }
    $result = Read-DeployGcloud $query
    if ($result -match '/versions/(\d+)\s+ENABLED$') {
        $mounts += "$secret=${secret}:$($Matches[1])"
    } elseif ($secret -in $RequiredSecrets) {
        throw "Falta la ultima version habilitada de $secret. Ejecuta primero 2-set-secrets.ps1."
    }
}
if ($Apply) {
    $hasPushPrivateKey = [bool]($mounts -match '^WEB_PUSH_PRIVATE_KEY=')
    if ([bool]$publicEnv.WEB_PUSH_PUBLIC_KEY -ne $hasPushPrivateKey) {
        throw 'Web Push necesita WEB_PUSH_PUBLIC_KEY y una version habilitada de WEB_PUSH_PRIVATE_KEY.'
    }
} else {
    Write-Host '# Se agregan los secretos opcionales con una ultima version habilitada.'
}

$backendRoot = Split-Path -Parent $PSScriptRoot
$tag = [DateTime]::UtcNow.ToString('yyyyMMddHHmmssfff')
$image = "$Region-docker.pkg.dev/$ProjectId/$ArtifactRepo/${ServiceName}:$tag"
$envJson = $publicEnv | ConvertTo-Json
$envPath = if ($Apply) {
    Join-Path ([IO.Path]::GetTempPath()) ("miski-wasi-{0}.yaml" -f [Guid]::NewGuid())
} else {
    'variables-publicas.yaml'
}
try {
    if ($Apply) {
        [IO.File]::WriteAllText($envPath, $envJson, (New-Object Text.UTF8Encoding($false)))
    } else {
        Write-Host "# Variables publicas para --env-vars-file`n$envJson"
    }
    Invoke-DeployGcloud @('builds', 'submit', $backendRoot, "--region=$Region", "--tag=$image",
        "--ignore-file=$(Join-Path $backendRoot '.gcloudignore')")
    Invoke-DeployGcloud @(
        'run', 'deploy', $ServiceName, "--region=$Region", "--image=$image",
        "--service-account=$RuntimeAccount", '--allow-unauthenticated', '--cpu=1', '--memory=512Mi',
        '--min=0', '--max=1', '--max-instances=1', '--scaling=auto',
        '--no-cpu-throttling', '--timeout=3600s', '--session-affinity', '--port=8080',
        '--startup-probe=httpGet.path=/api/health/ready,httpGet.port=8080,periodSeconds=2,timeoutSeconds=2,failureThreshold=60',
        "--network=$Network", "--subnet=$Subnet", '--vpc-egress=all-traffic',
        "--env-vars-file=$envPath", "--set-secrets=$($mounts -join ',')"
    )
    $urlQuery = @('run', 'services', 'describe', $ServiceName, "--region=$Region", '--format=value(status.url)')
    if ($Apply) {
        $serviceUrl = Read-DeployGcloud $urlQuery
        if (-not $serviceUrl) { throw 'No se pudo obtener la URL de Cloud Run.' }
        Write-Host "Servicio: $serviceUrl"
        Write-Host "VITE_API_BASE_URL=$serviceUrl/api"
    } else {
        Invoke-DeployGcloud $urlQuery
    }
} finally {
    if ($Apply) { [IO.File]::Delete($envPath) }
}
