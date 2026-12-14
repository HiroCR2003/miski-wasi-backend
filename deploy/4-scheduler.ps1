[CmdletBinding()]
param([switch]$Apply)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'config.ps1')

Ensure-DeployResource -Probe @('iam', 'service-accounts', 'describe', $SchedulerAccount, '--format=value(email)') -Create @(
    'iam', 'service-accounts', 'create', $SchedulerAccountId, '--display-name=Miski Wasi Cloud Scheduler'
)
Ensure-DeployResource -Probe @('iam', 'roles', 'describe', $SchedulerRoleId, '--format=value(name)') -Create @(
    'iam', 'roles', 'create', $SchedulerRoleId, '--title=Miski Wasi Cloud Run scaling',
    '--permissions=run.services.update', '--stage=GA'
)
Invoke-DeployGcloud @(
    'run', 'services', 'add-iam-policy-binding', $ServiceName, "--region=$Region",
    "--member=serviceAccount:$SchedulerAccount", "--role=projects/$ProjectId/roles/$SchedulerRoleId"
)
Invoke-DeployGcloud @(
    'iam', 'service-accounts', 'add-iam-policy-binding', $RuntimeAccount,
    "--member=serviceAccount:$SchedulerAccount", '--role=roles/iam.serviceAccountUser'
)

$parent = "projects/$ProjectId/locations/$Region"
$jobsUrl = "https://cloudscheduler.googleapis.com/v1/$parent/jobs"
$runUrl = "https://run.googleapis.com/v2/$parent/services/${ServiceName}?updateMask=scaling.minInstanceCount"
$authorization = $null
if ($Apply) {
    $token = Read-DeployGcloud @('auth', 'print-access-token')
    if (-not $token) { throw 'Inicia sesion con gcloud antes de configurar Scheduler.' }
    $authorization = @{ Authorization = "Bearer $token" }
}

function Set-MinimumJob([string]$Name, [string]$Schedule, [int]$Instances) {
    # The REST API supports PATCH with a body on the HTTP target.
    $runBody = @{ scaling = @{ minInstanceCount = $Instances } } | ConvertTo-Json -Compress
    $job = @{
        name = "$parent/jobs/$Name"
        schedule = $Schedule
        timeZone = 'America/Lima'
        httpTarget = @{
            uri = $runUrl
            httpMethod = 'PATCH'
            headers = @{ 'Content-Type' = 'application/json' }
            body = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($runBody))
            oauthToken = @{
                serviceAccountEmail = $SchedulerAccount
                scope = 'https://www.googleapis.com/auth/cloud-platform'
            }
        }
    }
    $body = $job | ConvertTo-Json -Depth 6 -Compress
    $jobUpdateUrl = "$jobsUrl/${Name}?updateMask=schedule,timeZone,httpTarget"
    $probe = @('scheduler', 'jobs', 'describe', $Name, "--location=$Region", '--format=value(name)')
    if (-not $Apply) {
        Invoke-DeployGcloud $probe
        Write-Host "POST $jobsUrl (si no existe) o PATCH $jobUpdateUrl (si existe)"
        Write-Host $body
        Write-Host "# Body que Scheduler envia a Cloud Run: $runBody"
        return
    }
    if (Read-DeployGcloud $probe) {
        $null = Invoke-RestMethod -Method Patch -Uri $jobUpdateUrl -Headers $authorization -ContentType 'application/json' -Body $body
    } else {
        $null = Invoke-RestMethod -Method Post -Uri $jobsUrl -Headers $authorization -ContentType 'application/json' -Body $body
    }
    Write-Host "Scheduler: $Name, $Schedule (America/Lima), minimo $Instances."
}

Set-MinimumJob "$ServiceName-open" '40 11 * * 1-5' 1
Set-MinimumJob "$ServiceName-close" '0 17 * * *' 0
