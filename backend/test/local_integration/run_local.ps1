param([string]$OutputDirectory, [ValidateSet('all','recovery','restart')][string]$Group = 'all')
$ErrorActionPreference = 'Stop'
$runId = 'patchwork-local-' + [guid]::NewGuid().ToString('N')
$repo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../../..'))
if (-not $OutputDirectory) { $OutputDirectory = Join-Path ([IO.Path]::GetTempPath()) $runId }
[IO.Directory]::CreateDirectory($OutputDirectory) | Out-Null
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
$resources = [ordered]@{ run = $runId; containers = @(); network = $null; volume = $null; images = @(); output = $OutputDirectory }
function Invoke-TestDocker {
    $result = & docker --context desktop-linux @args
    if ($LASTEXITCODE -ne 0) { throw "Docker operation failed: $($args[0])" }
    return $result
}
function Save-Manifest { $resources | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $OutputDirectory 'resources.json') }
$endpoint = Invoke-TestDocker context inspect desktop-linux --format '{{.Endpoints.docker.Host}}'
if ($endpoint -ne 'npipe:////./pipe/dockerDesktopLinuxEngine') { throw 'Only this machine Docker Desktop Linux endpoint is allowed' }
$runnerTag = "${runId}-runner:local"
$executionTag = "${runId}-execution:local"
$exitCode = 1
try {
    Invoke-TestDocker info --format 'CPUs={{.NCPU}} Memory={{.MemTotal}} Cgroup={{.CgroupVersion}}' | Write-Host
    Invoke-TestDocker build -q -t $runnerTag -f (Join-Path $PSScriptRoot 'Dockerfile.runner') $PSScriptRoot | Write-Host
    $resources.images += (Invoke-TestDocker image inspect $runnerTag --format '{{.Id}}'); Save-Manifest
    Invoke-TestDocker build -q -t $executionTag -f (Join-Path $PSScriptRoot 'Dockerfile.execution') $PSScriptRoot | Write-Host
    $resources.images += (Invoke-TestDocker image inspect $executionTag --format '{{.Id}}'); Save-Manifest
    $resources.network = Invoke-TestDocker network create --internal $runId; Save-Manifest
    $resources.volume = Invoke-TestDocker volume create "${runId}-ledger"; Save-Manifest
    $redisId = Invoke-TestDocker create --name "${runId}-redis" --network $resources.network --network-alias test-redis --memory 64m --memory-swap 64m --cpus 0.25 redis:7-alpine redis-server --save '' --appendonly no --maxmemory 32mb --maxmemory-policy noeviction
    $resources.containers += $redisId; Save-Manifest
    Invoke-TestDocker start $redisId | Write-Host
    $runnerId = Invoke-TestDocker create --name "${runId}-runner" --network $resources.network --memory 384m --memory-swap 384m --cpus 1 --pids-limit 128 `
        --mount 'type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock' `
        --mount "type=bind,source=$repo/backend,target=/src,readonly" `
        --mount "type=bind,source=$PSScriptRoot,target=/tests,readonly" `
        --mount "type=bind,source=$OutputDirectory,target=/results" `
        --mount "type=volume,source=$($resources.volume),target=/state" `
        -e "PATCHWORK_LOCAL_TEST_RUN=$runId" -e "PATCHWORK_TEST_IMAGE=$executionTag" `
        -e "PATCHWORK_TEST_GROUP=$Group" -e "PATCHWORK_TEST_REDIS_ID=$redisId" `
        -e REDIS_HOST=test-redis -e SUPPORTED_IMAGES= -e PATCHWORK_STORAGE_DIR=/state/images $runnerTag
    $resources.containers += $runnerId; Save-Manifest
    Invoke-TestDocker start $runnerId | Write-Host
    & docker --context desktop-linux logs --follow $runnerId
    $exitCode = [int](Invoke-TestDocker wait $runnerId)
} finally {
    # Exact IDs returned by this run only. No prune, prefix discovery or label deletion.
    foreach ($containerId in $resources.containers) { & docker --context desktop-linux rm -f -v $containerId | Write-Host }
    if ($resources.network) { & docker --context desktop-linux network rm $resources.network | Write-Host }
    if ($resources.volume) { & docker --context desktop-linux volume rm $resources.volume | Write-Host }
    foreach ($imageId in $resources.images) { & docker --context desktop-linux image rm $imageId | Write-Host }
    Save-Manifest
    Write-Host "Results and exact resource manifest: $OutputDirectory"
}
exit $exitCode
