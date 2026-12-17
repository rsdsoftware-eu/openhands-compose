# Run with Windows PowerShell 5.1 or PowerShell 7; no Docker daemon or account needed.
$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$temporaryRoot = [IO.Path]::GetTempPath()
$fixture = Join-Path $temporaryRoot ('openhands-launcher-test-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $fixture | Out-Null
$calls = [Collections.Generic.List[object]]::new()
$global:OpenHandsTestCalls = $calls
$global:OpenHandsTestFixture = $fixture
$global:OpenHandsTestPromptCount = 0
$global:OpenHandsTestSelection = ''
$global:OpenHandsTestVolumeExists = $false
$global:OpenHandsTestFailSetup = $false
function Assert-True($Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}
function Read-Host {
    $global:OpenHandsTestPromptCount++
    $global:OpenHandsTestLastPrompt = $args[0]
    return $global:OpenHandsTestSelection
}
function docker {
    $global:OpenHandsTestCalls.Add(@{ Arguments = @($args); DataPath = $env:OPENHANDS_DATA_PATH; CanvasImage = $env:CANVAS_IMAGE })
    $global:LASTEXITCODE = 0
    if ($args[0] -eq 'info') { return 'linux' }
    if ($args[0] -eq 'volume') {
        $global:LASTEXITCODE = if ($global:OpenHandsTestVolumeExists) { 0 } else { 1 }
        return
    }
    if ($args[0] -eq 'run') {
        if ($global:OpenHandsTestFailSetup) { $global:LASTEXITCODE = 1; return }
        foreach ($name in @('session_api_key', 'encryption_key', 'bootstrap.json')) {
            $file = Join-Path $global:OpenHandsTestFixture ".secrets/$name"
            if (-not (Test-Path -LiteralPath $file)) { [IO.File]::WriteAllText($file, 'fake-test-value') }
        }
    }
}
try {
    $launcher = Join-Path $fixture 'Start-OpenHands.ps1'
    Copy-Item -LiteralPath (Join-Path $repo 'Start-OpenHands.ps1') -Destination $launcher
    Copy-Item -LiteralPath (Join-Path $repo '.env.example') -Destination (Join-Path $fixture '.env.example')
    $storageFile = Join-Path $fixture '.storage/data-path'
    $predefinedFolder = Join-Path $fixture 'data'
    $output = @(& $launcher -Configure -SecretsOnly -SkipImagePull 6>&1) -join "`n"
    Assert-True ($output.Contains("Predefined local folder: $predefinedFolder")) 'Predefined local folder was not displayed.'
    Assert-True ($global:OpenHandsTestLastPrompt -eq "Data folder [$predefinedFolder]") 'Fresh setup prompt did not show the predefined folder.'
    Assert-True ((Get-Content -Raw -LiteralPath $storageFile).Trim() -eq $predefinedFolder.Replace('\', '/')) 'Enter did not save the predefined folder.'
    Remove-Item -LiteralPath $storageFile
    $global:OpenHandsTestVolumeExists = $true
    & $launcher -Configure -SecretsOnly -SkipImagePull
    Assert-True ($global:OpenHandsTestLastPrompt -eq 'Data folder [docker-volume]') 'Existing Docker-managed storage was silently changed.'
    Assert-True ((Get-Content -Raw -LiteralPath $storageFile).Trim() -eq 'docker-volume') 'Existing volume was not kept.'
    $global:OpenHandsTestSelection = 'local'
    & $launcher -Configure -SecretsOnly -SkipImagePull
    Assert-True ((Get-Content -Raw -LiteralPath $storageFile).Trim() -eq $predefinedFolder.Replace('\', '/')) 'local did not select the predefined folder.'
    $global:OpenHandsTestVolumeExists = $false
    $global:OpenHandsTestSelection = Join-Path $fixture 'local data'
    & $launcher -Configure -SecretsOnly -SkipImagePull
    $expectedPath = $global:OpenHandsTestSelection.Replace('\', '/')
    Assert-True ((Get-Content -Raw -LiteralPath $storageFile).Trim() -eq $expectedPath) 'Interactive folder was not saved.'
    $setup = @($calls | Where-Object { $_.Arguments[0] -eq 'run' })[-1]
    Assert-True ($setup.Arguments -contains '-it') 'Interactive setup did not allocate a terminal.'
    Assert-True ($setup.Arguments -contains '--interactive') 'Interactive credential prompts were not requested.'
    $before = @{}
    foreach ($file in Get-ChildItem -LiteralPath (Join-Path $fixture '.secrets') -File) {
        $before[$file.Name] = (Get-FileHash -LiteralPath $file.FullName).Hash
    }
    $global:OpenHandsTestSelection = ''
    & $launcher -Configure -SecretsOnly -SkipImagePull
    Assert-True ($global:OpenHandsTestLastPrompt -eq ("Data folder [$($expectedPath.Replace('/', '\'))]")) 'Saved custom folder was not displayed as the next default.'
    Assert-True ((Get-Content -Raw -LiteralPath $storageFile).Trim() -eq $expectedPath) 'Enter did not preserve the folder.'
    & $launcher -SkipImagePull
    $up = @($calls | Where-Object { $_.Arguments -contains 'up' })[-1]
    Assert-True ($up.DataPath -eq $expectedPath) 'Normal startup did not reuse the folder.'
    & $launcher -Stop
    Assert-True ($calls[$calls.Count - 1].DataPath -eq $expectedPath) 'Stop did not reuse the folder.'
    $global:OpenHandsTestSelection = 'docker-volume'
    & $launcher -Configure -SecretsOnly -SkipImagePull
    Assert-True ((Get-Content -Raw -LiteralPath $storageFile).Trim() -eq 'docker-volume') 'Named-volume choice was not saved.'
    Assert-True (Test-Path -LiteralPath $expectedPath -PathType Container) 'Switching storage deleted previous data.'
    $pendingFolder = Join-Path $fixture 'pending data'
    $global:OpenHandsTestSelection = $pendingFolder
    $global:OpenHandsTestFailSetup = $true
    $failed = $false
    try { & $launcher -Configure -SecretsOnly -SkipImagePull }
    catch { $failed = $_.Exception.Message -match 'Secret configuration failed' }
    Assert-True $failed 'Credential setup failure was not simulated.'
    Assert-True ((Get-Content -Raw -LiteralPath $storageFile).Trim() -eq $pendingFolder.Replace('\', '/')) 'Credential failure discarded the chosen folder.'
    $global:OpenHandsTestFailSetup = $false
    $global:OpenHandsTestSelection = ''
    & $launcher -Configure -SecretsOnly -SkipImagePull
    Assert-True ($global:OpenHandsTestLastPrompt -eq "Data folder [$pendingFolder]") 'Chosen folder was not restored after credential failure.'
    foreach ($file in Get-ChildItem -LiteralPath (Join-Path $fixture '.secrets') -File) {
        Assert-True ((Get-FileHash -LiteralPath $file.FullName).Hash -eq $before[$file.Name]) 'Rerunning changed saved authentication keys.'
    }
    $env:CANVAS_IMAGE = 'openhands-compose-canvas:1.48.0'
    & $launcher -SecretsOnly -SkipImagePull
    $setup = @($calls | Where-Object { $_.Arguments[0] -eq 'run' })[-1]
    Assert-True ($setup.CanvasImage -eq 'openhands-compose-canvas:1.54.0') 'Previous built-in image was not upgraded.'
    Assert-True ($setup.Arguments -contains 'openhands-compose-canvas:1.54.0') 'Setup did not use the upgraded image.'
    $env:CANVAS_IMAGE = 'example/custom-canvas:pinned'
    $previousBuilds = @($calls | Where-Object { $_.Arguments[0] -eq 'build' }).Count
    & $launcher -SecretsOnly -SkipImagePull
    $setup = @($calls | Where-Object { $_.Arguments[0] -eq 'run' })[-1]
    Assert-True ($setup.Arguments -contains 'example/custom-canvas:pinned') 'Custom image was overwritten.'
    Assert-True (@($calls | Where-Object { $_.Arguments[0] -eq 'build' }).Count -eq $previousBuilds) 'Custom image was rebuilt as the project image.'
    $env:CANVAS_IMAGE = 'openhands-compose-canvas:1.54.0'
    foreach ($removed in @('BootstrapFile', 'CodexAuthFile', 'OpenCodeGoTokenFile', 'GitHubTokenFile', 'LoginCodex', 'Model', 'OpenCodeGoModel', 'DefaultProvider', 'DataPath')) {
        $arguments = @{}; $arguments[$removed] = 'unused'
        $failed = $false
        $previousCalls = $calls.Count
        try { & $launcher @arguments }
        catch { $failed = $_.FullyQualifiedErrorId -match 'NamedParameterNotFound' }
        Assert-True $failed "Removed configuration option was accepted: $removed"
        Assert-True ($calls.Count -eq $previousCalls) 'Rejected configuration invoked Docker.'
    }
    foreach ($invalid in @('relative/path', "C:\invalid`npath")) {
        $failed = $false
        $global:OpenHandsTestSelection = $invalid
        try { & $launcher -Configure -SecretsOnly -SkipImagePull } catch { $failed = $true }
        Assert-True $failed 'Invalid folder was accepted.'
    }
    $occupied = Join-Path $fixture 'occupied'
    New-Item -ItemType Directory -Path $occupied | Out-Null
    Set-Content -LiteralPath (Join-Path $occupied 'saved-data') -Value 'retain me'
    Remove-Item -LiteralPath (Join-Path $fixture '.secrets/session_api_key')
    $failed = $false
    $global:OpenHandsTestSelection = $occupied
    try { & $launcher -Configure -SecretsOnly -SkipImagePull }
    catch { $failed = $_.Exception.Message -match 'authentication keys are missing' }
    Assert-True $failed 'Existing data without its authentication key was accepted.'
    Assert-True ((Get-Content -LiteralPath (Join-Path $occupied 'saved-data')) -eq 'retain me') 'Existing data was changed.'
    Write-Output "PASS: PowerShell $($PSVersionTable.PSVersion) console setup, saved storage, removed-option rejection, and missing-key protection."
} finally {
    # Delete only this test's resolved temporary directory.
    $resolvedFixture = [IO.Path]::GetFullPath($fixture)
    $resolvedTemp = [IO.Path]::GetFullPath($temporaryRoot).TrimEnd('\') + '\'
    if (-not $resolvedFixture.StartsWith($resolvedTemp, [StringComparison]::OrdinalIgnoreCase) -or
        (Split-Path $resolvedFixture -Leaf) -notlike 'openhands-launcher-test-*') {
        throw 'Refusing to remove a path outside the test temporary directory.'
    }
    Remove-Item -LiteralPath $resolvedFixture -Recurse -Force
}
