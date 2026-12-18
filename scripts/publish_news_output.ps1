[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$OutputRoot,

    [Parameter(Mandatory = $true)]
    [string]$WorkRoot,

    [Parameter(Mandatory = $true)]
    [ValidatePattern('^\d{4}-\d{2}-\d{2}$')]
    [string]$Date,

    [Parameter(Mandatory = $true)]
    [ValidateRange(1, 999)]
    [int]$Sequence,

    [Parameter(Mandatory = $true)]
    [Alias('ChineseTitle')]
    [string]$CoverTitle,

    [Parameter(Mandatory = $true)]
    [string]$CoverSubtitle,

    [Parameter(Mandatory = $true)]
    [string]$FinalVideo,

    [Parameter(Mandatory = $true)]
    [string]$Cover,

    [Parameter(Mandatory = $true)]
    [string]$AcceptanceReport,

    [Parameter(Mandatory = $true)]
    [string]$EditorialReport,

    [string]$PythonExecutable = 'python',

    [switch]$Replace
)

$ErrorActionPreference = 'Stop'

# Every "is inside" test is built from this, so the same rule holds on either operating system.
$script:DirSeparator = [System.IO.Path]::DirectorySeparatorChar

function Expand-LocalPath {
    param([Parameter(Mandatory = $true)][string]$Path)
    # A leading ~ is the user's home folder, which is how config output.platform_roots writes it.
    if ($Path -eq '~' -or $Path.StartsWith(([string]'~' + $script:DirSeparator))) {
        $homeDirectory = if ($IsWindows) { $env:USERPROFILE } else { $HOME }
        $Path = Join-Path $homeDirectory $Path.Substring(1).TrimStart([System.IO.Path]::DirectorySeparatorChar)
    }
    return [System.Environment]::ExpandEnvironmentVariables($Path)
}

function Get-NormalizedPath {
    param([Parameter(Mandatory = $true)][string]$Path)
    $fullPath = [System.IO.Path]::GetFullPath((Expand-LocalPath $Path))
    if ($fullPath.Length -gt 1) {
        $fullPath = $fullPath.TrimEnd('\', '/')
    }
    return $fullPath
}

function Assert-PathInside {
    param(
        [Parameter(Mandatory = $true)][string]$Child,
        [Parameter(Mandatory = $true)][string]$Parent,
        [Parameter(Mandatory = $true)][string]$Label
    )

    $childPath = Get-NormalizedPath $Child
    $parentPath = Get-NormalizedPath $Parent
    if (-not $childPath.StartsWith($parentPath + $script:DirSeparator, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "$Label escapes its required root: $childPath"
    }
}

if (-not $OutputRoot) {
    # 缺省输出根目录从仓库根 config.json 读取：先取本系统的 output.platform_roots，没有再取 output.root
    $configPath = Join-Path $PSScriptRoot '..' 'config.json'
    if (Test-Path -LiteralPath $configPath) {
        $cfg = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
        $platformKey = if ($IsWindows) { 'win32' } elseif ($IsMacOS) { 'darwin' } else { 'linux' }
        $platformRoots = $cfg.output.PSObject.Properties['platform_roots']
        if ($platformRoots) {
            $platformRoot = $platformRoots.Value.PSObject.Properties[$platformKey]
            if ($platformRoot -and "$($platformRoot.Value)".Trim()) { $OutputRoot = [string]$platformRoot.Value }
        }
        if (-not $OutputRoot) { $OutputRoot = [string]$cfg.output.root }
    }
    if (-not $OutputRoot) { throw '未提供 -OutputRoot，且 config.json 缺少 output.root。' }
}
$outputPath = Get-NormalizedPath $OutputRoot
$workPath = Get-NormalizedPath $WorkRoot
$videoPath = Get-NormalizedPath $FinalVideo
$coverPath = Get-NormalizedPath $Cover
$title = $CoverTitle.Trim()
$subtitle = $CoverSubtitle.Trim()
# 完整封面标题 = 主标题 + 全角逗号 + 副标题，与封面两行文字逐字一致，作为最终 MP4 文件名。
if (-not $subtitle) { throw 'CoverSubtitle is required; the cover subtitle is part of the canonical video file name.' }
$fullTitle = "$title，$subtitle"

if ($outputPath -eq $workPath) {
    throw 'OutputRoot and WorkRoot must be different directories.'
}
if ($workPath.StartsWith($outputPath + $script:DirSeparator, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw 'WorkRoot must not be inside OutputRoot.'
}
if (-not (Test-Path -LiteralPath $videoPath -PathType Leaf)) {
    throw "Final video not found: $videoPath"
}
if (-not (Test-Path -LiteralPath $coverPath -PathType Leaf)) {
    throw "Cover not found: $coverPath"
}
if ([System.IO.Path]::GetExtension($videoPath).ToLowerInvariant() -ne '.mp4') {
    throw 'FinalVideo must be an MP4 file.'
}
if ([System.IO.Path]::GetExtension($coverPath).ToLowerInvariant() -ne '.png') {
    throw 'Cover must be a PNG file.'
}
$acceptance = Get-Content -LiteralPath $AcceptanceReport -Raw | ConvertFrom-Json
if ($acceptance.status -ne 'FINAL_READY' -or $acceptance.diagnostic -eq $true) {
    throw 'Only a reviewed FINAL_READY acceptance report may publish; internal regressions are not deliverables.'
}
if ($acceptance.video_sha256 -ne (Get-FileHash -LiteralPath $videoPath -Algorithm SHA256).Hash.ToLowerInvariant() -or
    $acceptance.cover_sha256 -ne (Get-FileHash -LiteralPath $coverPath -Algorithm SHA256).Hash.ToLowerInvariant() -or
    $acceptance.cover_title -cne $title -or $acceptance.cover_title_full -cne $fullTitle) {
    throw 'Acceptance hashes/titles do not match these exact deliverables.'
}
foreach ($gate in @('visual','audio','facts','muted_reading','voiced_playback')) {
    if ($acceptance.review.$gate -ne 'passed') { throw "Missing completed review: $gate" }
}
$editorialPath = Get-NormalizedPath $EditorialReport
if ($acceptance.editorial_report_sha256 -ne (Get-FileHash -LiteralPath $editorialPath -Algorithm SHA256).Hash.ToLowerInvariant()) {
    throw 'Editorial record changed after acceptance, or acceptance lacks its hash. Recheck the exact copy and files.'
}
$editorial = Get-Content -LiteralPath $editorialPath -Raw | ConvertFrom-Json
if ([string]::IsNullOrWhiteSpace($acceptance.content_id) -or $acceptance.content_id -cne $editorial.content_id) {
    throw 'Acceptance content_id must match the editorial record and production ledger.'
}
# Unix hosts usually ship no bare "python"; use python3 there.
if ($PythonExecutable -eq 'python' -and -not (Get-Command 'python' -ErrorAction SilentlyContinue)) {
    $PythonExecutable = 'python3'
}
$editorialCheck = & $PythonExecutable (Join-Path $PSScriptRoot 'editorial_contract.py') verify `
    --report $editorialPath --video $videoPath --cover $coverPath --title $title --subtitle $subtitle
if ($LASTEXITCODE -ne 0) {
    throw "Editorial binding verification failed: $editorialCheck"
}
$machinePath = [System.IO.Path]::GetFullPath((Join-Path (Split-Path -Parent (Get-NormalizedPath $AcceptanceReport)) $acceptance.machine_report))
if ($acceptance.machine_report_sha256 -ne (Get-FileHash -LiteralPath $machinePath -Algorithm SHA256).Hash.ToLowerInvariant()) {
    throw 'Machine QA report changed after acceptance.'
}
$machine = Get-Content -LiteralPath $machinePath -Raw | ConvertFrom-Json
if ($machine.passed -ne $true -or $machine.diagnostic_only -eq $true -or
    $machine.validation_scope -ne 'production_machine_checks' -or $machine.sha256 -ne $acceptance.video_sha256) {
    throw 'Production machine QA failed, is legacy/internal, or belongs to another video.'
}
if ([string]::IsNullOrWhiteSpace($title) -or $title -notmatch '[\p{IsCJKUnifiedIdeographs}]') {
    throw 'CoverTitle must contain at least one Chinese character.'
}
# The Windows set is applied on every system, so a title accepted on one host is a valid file name on the other.
$invalidChars = [char[]]@('"', '<', '>', '|', ':', '*', '?', '\', '/') + [char[]](0..31 | ForEach-Object { [char]$_ })
if ($title.IndexOfAny($invalidChars) -ge 0 -or $fullTitle.IndexOfAny($invalidChars) -ge 0) {
    throw 'Cover title contains invalid Windows filename characters. Rewrite the cover title before rendering; do not silently rename only the file.'
}

$dateDir = Join-Path $outputPath $Date
$topicFolderName = "$Sequence.$title"
$destinationVideo = Join-Path $dateDir "$Sequence.$fullTitle.mp4"
Assert-PathInside -Child $dateDir -Parent $outputPath -Label 'Date directory'
Assert-PathInside -Child $destinationVideo -Parent $dateDir -Label 'Video destination'

if (-not $PSCmdlet.ShouldProcess($destinationVideo, 'Publish one clean news deliverable')) { return }
New-Item -ItemType Directory -Force -Path $dateDir | Out-Null
# A sequence identifies one item for the day even if the title changes.
$matching = @(Get-ChildItem -LiteralPath $dateDir -File | Where-Object { $_.Extension -ieq '.mp4' -and $_.Name -match "^$Sequence\." })
if ($matching.Count -gt 1) { throw "Multiple videos already use sequence $Sequence in $dateDir" }
if ($matching.Count -gt 0 -and -not $Replace) { throw "Sequence $Sequence already exists. Use -Replace to archive and replace it: $dateDir" }
$tempVideo = Join-Path $dateDir ('.publishing-' + [guid]::NewGuid().ToString('N') + '.mp4')
Assert-PathInside -Child $tempVideo -Parent $dateDir -Label 'Temporary video'
try {
    Copy-Item -LiteralPath $videoPath -Destination $tempVideo
    if ((Get-FileHash -LiteralPath $tempVideo -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $videoPath -Algorithm SHA256).Hash) {
        throw 'Copied video hash differs from source.'
    }
    if ($matching.Count -gt 0) {
        $stamp = (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
        $archiveDir = Join-Path $workPath (Join-Path $Date (Join-Path $topicFolderName (Join-Path '历史版本' $stamp)))
        Assert-PathInside -Child $archiveDir -Parent $workPath -Label 'Archive directory'
        New-Item -ItemType Directory -Force -Path $archiveDir | Out-Null
        Move-Item -LiteralPath $matching[0].FullName -Destination $archiveDir
    }
    Move-Item -LiteralPath $tempVideo -Destination $destinationVideo
} catch {
    if (Test-Path -LiteralPath $tempVideo -PathType Leaf) { Remove-Item -LiteralPath $tempVideo }
    throw
}

[pscustomobject]@{
    ContentId = $acceptance.content_id
    Date = $Date
    Sequence = $Sequence
    Topic = $title
    FullTitle = $fullTitle
    OutputDirectory = $dateDir
    Video = $destinationVideo
    Cover = $coverPath
}
