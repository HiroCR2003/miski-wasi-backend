$ProjectId = 'miski-wasi'
$Region = 'us-central1'
$ServiceName = 'miski-wasi-api'
$ArtifactRepo = 'miski-wasi'
$RuntimeAccountId = 'miski-wasi-run'
$SchedulerAccountId = 'miski-wasi-scheduler'
$RuntimeAccount = "$RuntimeAccountId@$ProjectId.iam.gserviceaccount.com"
$SchedulerAccount = "$SchedulerAccountId@$ProjectId.iam.gserviceaccount.com"
$SchedulerRoleId = 'miskiWasiServiceScaling'
$Network = 'miski-wasi-vpc'
$Subnet = 'miski-wasi-run-central1'
$SubnetRange = '10.30.0.0/26'
$Router = 'miski-wasi-router'
$Nat = 'miski-wasi-nat'
$NatAddress = 'miski-wasi-egress-ip'
$PhotoBucket = if ($env:FIREBASE_STORAGE_BUCKET) {
    $env:FIREBASE_STORAGE_BUCKET.Trim() -replace '^gs://|/$', ''
} else {
    'BUCKET_EXISTENTE_DE_FIREBASE'
}
$HostingDomain = 'miski-wasi.web.app'
$HostingAlias = 'miski-wasi.firebaseapp.com'
$RequiredSecrets = @('MONGO_URI', 'ADMIN_TOKEN', 'STAFF_PIN_KEY', 'SMTP_USER', 'SMTP_PASS')
$OptionalSecrets = @('WEB_PUSH_PRIVATE_KEY', 'OPENAI_API_KEY', 'GEMINI_API_KEY')

function Format-GcloudCommand([string[]]$GcloudArgs) {
    $display = foreach ($arg in $GcloudArgs) {
        if ($arg -match '[\s|&<>"]') { '"' + ($arg -replace '"', '\"') + '"' } else { $arg }
    }
    'gcloud ' + ($display -join ' ') + " --project=$ProjectId --quiet"
}

function Invoke-DeployGcloud([string[]]$GcloudArgs) {
    if (-not $Apply) {
        Write-Host (Format-GcloudCommand $GcloudArgs)
        return
    }
    & gcloud @GcloudArgs "--project=$ProjectId" --quiet
    if ($LASTEXITCODE -ne 0) {
        throw "Fallo gcloud ($LASTEXITCODE): $(Format-GcloudCommand $GcloudArgs)"
    }
}

function Read-DeployGcloud([string[]]$GcloudArgs) {
    if (-not $Apply) { throw 'Las consultas de GCP requieren -Apply.' }
    $ErrorActionPreference = 'Continue'
    $output = & gcloud @GcloudArgs "--project=$ProjectId" --quiet 2>&1
    if ($LASTEXITCODE -eq 0) { return ($output -join "`n").Trim() }
    $diagnostic = $output -join "`n"
    if ($diagnostic -match 'PERMISSION_DENIED|\b403\b|permission denied') {
        throw "Sin permisos para: $(Format-GcloudCommand $GcloudArgs)"
    }
    if ($diagnostic -match 'NOT_FOUND|\b404\b|not found|does not exist|could not be found') {
        return $null
    }
    throw "Fallo la consulta: $(Format-GcloudCommand $GcloudArgs)"
}

function Ensure-DeployResource([string[]]$Probe, [string[]]$Create) {
    if (-not $Apply) { Write-Host "# Si falta: $(Format-GcloudCommand $Probe)" }
    if (-not $Apply -or -not (Read-DeployGcloud $Probe)) {
        Invoke-DeployGcloud $Create
    }
}

function Assert-PhotoBucket {
    if ($Apply -and ($PhotoBucket -eq 'BUCKET_EXISTENTE_DE_FIREBASE' -or $PhotoBucket -notmatch '^[a-z0-9][a-z0-9._-]+$')) {
        throw 'Define FIREBASE_STORAGE_BUCKET con el nombre del bucket existente.'
    }
}
