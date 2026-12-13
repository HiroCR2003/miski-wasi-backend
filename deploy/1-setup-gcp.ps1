[CmdletBinding()]
param([switch]$Apply)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'config.ps1')
Assert-PhotoBucket

Invoke-DeployGcloud @(
    'services', 'enable', 'run.googleapis.com', 'cloudbuild.googleapis.com',
    'artifactregistry.googleapis.com', 'secretmanager.googleapis.com', 'cloudscheduler.googleapis.com',
    'compute.googleapis.com', 'iam.googleapis.com', 'storage.googleapis.com'
)
Ensure-DeployResource -Probe @('artifacts', 'repositories', 'describe', $ArtifactRepo, "--location=$Region", '--format=value(name)') -Create @(
    'artifacts', 'repositories', 'create', $ArtifactRepo, "--location=$Region", '--repository-format=docker'
)
Ensure-DeployResource -Probe @('iam', 'service-accounts', 'describe', $RuntimeAccount, '--format=value(email)') -Create @(
    'iam', 'service-accounts', 'create', $RuntimeAccountId, '--display-name=Miski Wasi Cloud Run'
)
Invoke-DeployGcloud @(
    'storage', 'buckets', 'add-iam-policy-binding', "gs://$PhotoBucket",
    "--member=serviceAccount:$RuntimeAccount", '--role=roles/storage.objectAdmin'
)

foreach ($secret in $RequiredSecrets + $OptionalSecrets) {
    Ensure-DeployResource -Probe @('secrets', 'describe', $secret, '--format=value(name)') -Create @(
        'secrets', 'create', $secret, '--replication-policy=automatic'
    )
    Invoke-DeployGcloud @(
        'secrets', 'add-iam-policy-binding', $secret,
        "--member=serviceAccount:$RuntimeAccount", '--role=roles/secretmanager.secretAccessor'
    )
}

$builder = if ($Apply) {
    $identity = Read-DeployGcloud @('builds', 'get-default-service-account', "--region=$Region", '--format=value(serviceAccountEmail)')
    if ($identity -notmatch '([a-z0-9._-]+@[a-z0-9.-]+\.gserviceaccount\.com)$') {
        throw 'No se pudo identificar la cuenta de Cloud Build.'
    }
    $Matches[1]
} else {
    Invoke-DeployGcloud @('builds', 'get-default-service-account', "--region=$Region", '--format=value(serviceAccountEmail)')
    'CUENTA_PREDETERMINADA_CLOUD_BUILD'
}
Invoke-DeployGcloud @(
    'artifacts', 'repositories', 'add-iam-policy-binding', $ArtifactRepo, "--location=$Region",
    "--member=serviceAccount:$builder", '--role=roles/artifactregistry.writer'
)

Ensure-DeployResource -Probe @('compute', 'networks', 'describe', $Network, '--format=value(name)') -Create @(
    'compute', 'networks', 'create', $Network, '--subnet-mode=custom'
)
Ensure-DeployResource -Probe @('compute', 'networks', 'subnets', 'describe', $Subnet, "--region=$Region", '--format=value(name)') -Create @(
    'compute', 'networks', 'subnets', 'create', $Subnet, "--region=$Region", "--network=$Network", "--range=$SubnetRange"
)
Ensure-DeployResource -Probe @('compute', 'routers', 'describe', $Router, "--region=$Region", '--format=value(name)') -Create @(
    'compute', 'routers', 'create', $Router, "--region=$Region", "--network=$Network"
)
Ensure-DeployResource -Probe @('compute', 'addresses', 'describe', $NatAddress, "--region=$Region", '--format=value(address)') -Create @(
    'compute', 'addresses', 'create', $NatAddress, "--region=$Region", '--network-tier=PREMIUM'
)
Ensure-DeployResource -Probe @('compute', 'routers', 'nats', 'describe', $Nat, "--router=$Router", "--region=$Region", '--format=value(name)') -Create @(
    'compute', 'routers', 'nats', 'create', $Nat, "--router=$Router", "--region=$Region",
    "--nat-custom-subnet-ip-ranges=$Subnet", "--nat-external-ip-pool=$NatAddress"
)
$addressQuery = @('compute', 'addresses', 'describe', $NatAddress, "--region=$Region", '--format=value(address)')
if ($Apply) {
    $outboundIp = Read-DeployGcloud $addressQuery
    if (-not $outboundIp) { throw 'No se pudo obtener la IP de salida reservada.' }
    Write-Host "IP para Atlas Network Access: $outboundIp/32"
} else {
    Invoke-DeployGcloud $addressQuery
}
