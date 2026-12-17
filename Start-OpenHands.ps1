[CmdletBinding()]
param(
    [switch]$Configure,
    [string]$ProjectName,
    [switch]$SecretsOnly,
    [switch]$Stop,
    [switch]$SkipImagePull
)

$ErrorActionPreference = 'Stop'
$projectPath = $PSScriptRoot

function Assert-Native([string]$Description) {
    if ($LASTEXITCODE -ne 0) { throw "$Description failed (exit $LASTEXITCODE)." }
}

function Test-DockerCommand {
    # Windows PowerShell 5.1 turns redirected native stderr into ErrorRecords.
    # Missing plugins/volumes are expected probes, not terminating failures.
    $ErrorActionPreference = 'SilentlyContinue'
    & docker @args *> $null
    return ($LASTEXITCODE -eq 0)
}

function Get-DockerEngineType {
    # Keep native stderr visible without letting PowerShell 5.1 terminate
    # before we can explain how to recover from an unavailable engine.
    $ErrorActionPreference = 'Continue'
    $engineType = (& docker info --format '{{.OSType}}') -join ''
    if ($LASTEXITCODE -ne 0) {
        throw @"
Docker engine connection failed (exit $LASTEXITCODE).
Start Docker Desktop, wait for its engine to be running, and select Linux containers.
Run 'docker info' to verify the connection, then rerun this launcher command.
If you use another Docker engine, check 'docker context ls', DOCKER_HOST and DOCKER_CONTEXT.
"@
    }
    return $engineType.Trim()
}

Get-Command docker -ErrorAction Stop | Out-Null
# Check prerequisites before creating .env or touching credentials.
if ((Get-DockerEngineType) -ne 'linux') {
    throw 'A Linux Docker engine is required. On Windows, switch Docker Desktop to Linux containers.'
}
if (Test-DockerCommand compose version) { $composeCommand = @('compose') }
else {
    Get-Command docker-compose -ErrorAction Stop | Out-Null
    $composeCommand = @()
}

if (-not (Test-Path -LiteralPath (Join-Path $projectPath '.env'))) {
    Copy-Item -LiteralPath (Join-Path $projectPath '.env.example') -Destination (Join-Path $projectPath '.env')
}
# Only these public settings are loaded; the file is never executed as code.
$publicNames = @('COMPOSE_PROJECT_NAME', 'OPENHANDS_PORT', 'CANVAS_IMAGE', 'AGENT_SERVER_VERSION',
    'SESSION_IMAGE', 'SESSION_MEMORY', 'SESSION_CPUS', 'SESSION_PIDS_LIMIT', 'SESSION_IDLE_TIMEOUT', 'AUTO_CONNECT')
foreach ($line in Get-Content -LiteralPath (Join-Path $projectPath '.env')) {
    if ($line -match '^\s*([A-Z][A-Z0-9_]*)=(.*)$' -and $publicNames -contains $Matches[1]) {
        $name = $Matches[1]
        $value = $Matches[2].Trim().Trim('"').Trim("'")
        if (-not [Environment]::GetEnvironmentVariable($name, 'Process')) {
            [Environment]::SetEnvironmentVariable($name, $value, 'Process')
        }
    }
}
if (-not $ProjectName) { $ProjectName = $env:COMPOSE_PROJECT_NAME }
if (-not $ProjectName) { $ProjectName = 'openhands' }
if ($ProjectName -cnotmatch '^[a-z0-9][a-z0-9_-]*$') { throw 'ProjectName must use lowercase letters, digits, underscores or hyphens.' }
$env:COMPOSE_PROJECT_NAME = $ProjectName
$storageFile = Join-Path $projectPath '.storage/data-path'
$defaultDataPath = Join-Path $projectPath 'data'
$DataPath = if (Test-Path -LiteralPath $storageFile) {
    [IO.File]::ReadAllText($storageFile).TrimEnd("`r", "`n")
} elseif (Test-DockerCommand volume inspect "${ProjectName}_data") {
    # Preserve existing installations instead of silently hiding history.
    'docker-volume'
} else { $defaultDataPath }
if ($Configure -and -not $Stop) {
    $displayDataPath = $DataPath.Replace('/', '\')
    Write-Host "Predefined local folder: $defaultDataPath"
    if ($DataPath -eq 'docker-volume') {
        Write-Host "Current storage: Docker-managed volume ${ProjectName}_data (inside Docker)."
    }
    Write-Host 'Press Enter to keep the default shown below, enter another absolute folder, or type local to use the predefined folder.'
    Write-Host 'Type docker-volume to use Docker-managed storage. Your choice is saved as the default for future runs.'
    Write-Host 'Changing storage does not move chats or workspace files; previous data is retained at its old location.'
    $selection = Read-Host "Data folder [$displayDataPath]"
    if ($selection) { $DataPath = $selection }
}
if ($DataPath -eq 'local') { $DataPath = $defaultDataPath }
if ($DataPath -ne 'docker-volume') {
    if ($DataPath -notmatch '^[A-Za-z]:[\\/]' -or $DataPath.Substring(2) -match '[:\x00-\x1f]') {
        throw 'Data folder must be an absolute local Windows folder (for example C:\OpenHandsData), or docker-volume.'
    }
    $DataPath = [IO.Path]::GetFullPath($DataPath).Replace('\', '/')
    if (Test-Path -LiteralPath $DataPath) {
        if (-not (Test-Path -LiteralPath $DataPath -PathType Container)) { throw 'Data folder must be a directory.' }
    } elseif (-not $Stop) { New-Item -ItemType Directory -Path $DataPath -Force | Out-Null }
    $env:OPENHANDS_DATA_PATH = $DataPath
} else { $env:OPENHANDS_DATA_PATH = $null }
$canvasImage = if ($env:CANVAS_IMAGE) { $env:CANVAS_IMAGE } else { 'openhands-compose-canvas:1.54.0' }
# Earlier generated .env files name the previous project-built image.
if ($canvasImage -eq 'openhands-compose-canvas:1.48.0') { $canvasImage = 'openhands-compose-canvas:1.54.0' }
$env:CANVAS_IMAGE = $canvasImage
$sessionImage = if ($env:SESSION_IMAGE) { $env:SESSION_IMAGE } else { 'ghcr.io/openhands/agent-server:1.64.0-python' }
$composeArgs = @('--project-name', $ProjectName, '--env-file', (Join-Path $projectPath '.env'), '-f', (Join-Path $projectPath 'compose.yaml'))

function Invoke-Compose {
    $ErrorActionPreference = 'Continue'
    if ($composeCommand.Count) { & docker @composeCommand @composeArgs @args }
    else { & docker-compose @composeArgs @args }
    Assert-Native 'Docker Compose'
}

if ($Stop) {
    Invoke-Compose stop canvas
    $runtimeIds = @(& docker ps -aq --filter "label=io.openhands.compose.project=$ProjectName")
    Assert-Native 'Conversation container discovery'
    if ($runtimeIds.Count) {
        & docker rm -f @runtimeIds | Out-Null
        Assert-Native 'Conversation container removal'
    }
    Invoke-Compose down --remove-orphans
    Write-Host 'OpenHands stopped. Persistent data and secret files retained.'
    return
}

$secretPath = Join-Path $projectPath '.secrets'
New-Item -ItemType Directory -Force -Path $secretPath | Out-Null
$existingData = if ($DataPath -eq 'docker-volume') {
    Test-DockerCommand volume inspect "${ProjectName}_data"
} else { @(Get-ChildItem -LiteralPath $DataPath -Force).Count -gt 0 }
if ($existingData -and (-not (Test-Path -LiteralPath (Join-Path $secretPath 'session_api_key')) -or -not (Test-Path -LiteralPath (Join-Path $secretPath 'encryption_key')))) {
    throw 'Existing data found but authentication keys are missing. Restore .secrets from the matching backup.'
}
# Remember the validated choice even if later credential setup is cancelled.
New-Item -ItemType Directory -Force -Path (Split-Path $storageFile) | Out-Null
[IO.File]::WriteAllText($storageFile, "$DataPath`n", [Text.UTF8Encoding]::new($false))
Write-Host "Default data storage saved: $DataPath"
# Set the Windows ACL before writing any credentials. Docker Desktop uses the
# current user's access; SYSTEM retains access for service operations.
if ($env:OS -eq 'Windows_NT') {
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $systemSid = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    $acl = Get-Acl -LiteralPath $secretPath
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($rule in @($acl.Access)) { $null = $acl.RemoveAccessRuleSpecific($rule) }
    foreach ($identity in @($sid, $systemSid)) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($identity, 'FullControl', $inherit, 'None', 'Allow'))
    }
    # Persist the modified DACL only. Set-Acl also attempts SACL updates on
    # some Windows/PowerShell combinations and incorrectly requires admin.
    $directoryInfo = Get-Item -LiteralPath $secretPath
    if ($PSVersionTable.PSVersion.Major -ge 7) {
        [IO.FileSystemAclExtensions]::SetAccessControl($directoryInfo, $acl)
    } else { $directoryInfo.SetAccessControl($acl) }
    foreach ($file in Get-ChildItem -LiteralPath $secretPath -File) {
        $fileAcl = Get-Acl -LiteralPath $file.FullName
        $fileAcl.SetAccessRuleProtection($true, $false)
        foreach ($rule in @($fileAcl.Access)) { $null = $fileAcl.RemoveAccessRuleSpecific($rule) }
        foreach ($identity in @($sid, $systemSid)) {
            $fileAcl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($identity, 'FullControl', 'Allow'))
        }
        if ($PSVersionTable.PSVersion.Major -ge 7) {
            [IO.FileSystemAclExtensions]::SetAccessControl($file, $fileAcl)
        } else { $file.SetAccessControl($fileAcl) }
    }
}
if ($canvasImage -eq 'openhands-compose-canvas:1.54.0') {
    $buildArgs = @('build', '--tag', $canvasImage, '--file', (Join-Path $projectPath 'Dockerfile'))
    if (-not $SkipImagePull) { $buildArgs += '--pull' }
    & docker @buildArgs $projectPath
    Assert-Native 'Pinned Canvas image build'
} elseif (-not $SkipImagePull) {
    & docker pull $canvasImage
    Assert-Native 'Canvas image download'
}
$setupArgs = @('run', '--rm', '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
    '--tmpfs', '/tmp:exec,mode=1777',
    '--workdir', '/tmp', '--mount', "type=bind,source=$secretPath,target=/configuration",
    '--mount', "type=bind,source=$(Join-Path $projectPath 'files'),target=/opt/openhands-compose,readonly")
if ($Configure) { $setupArgs += '-it' }
$configureArgs = @('configure')
if ($Configure) { $configureArgs += '--interactive' }
& docker @setupArgs --entrypoint python3 $canvasImage -B /opt/openhands-compose/compose_support.py @configureArgs
Assert-Native 'Secret configuration'
if ($SecretsOnly) { Write-Host 'Secrets configured. Run this script without -SecretsOnly to start.'; return }

if (-not $SkipImagePull) {
    & docker pull $sessionImage
    Assert-Native 'Session image download'
}
Invoke-Compose config --quiet
# A recreated controller rereads secret files; a new bootstrap imports updates.
Invoke-Compose up -d --force-recreate canvas
Write-Host 'Waiting for the backend and credential checks. Initial backend dependency downloads can take several minutes.'
Invoke-Compose run --rm --no-deps bootstrap
$port = if ($env:OPENHANDS_PORT) { $env:OPENHANDS_PORT } else { '8000' }
if (-not $env:AUTO_CONNECT -or $env:AUTO_CONNECT -ieq 'true') {
    Write-Host "OpenHands ready: http://localhost:$port/ . The local browser connects automatically; configured agent and integrations are ready."
} else {
    Write-Host "OpenHands ready: http://localhost:$port/ . Manual backend connection is enabled; enter the key from .secrets/session_api_key."
}
