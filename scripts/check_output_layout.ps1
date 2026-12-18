[CmdletBinding()]
param(
    [string]$OutputRoot
)

$ErrorActionPreference = 'Stop'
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
if ($OutputRoot -eq '~' -or $OutputRoot.StartsWith('~/')) {
    $OutputRoot = Join-Path $HOME $OutputRoot.Substring(1).TrimStart('/')
}
$outputPath = [System.IO.Path]::GetFullPath($OutputRoot)
if ($outputPath.Length -gt 1) { $outputPath = $outputPath.TrimEnd('\', '/') }
$issues = [System.Collections.Generic.List[object]]::new()
# Finder keeps its view settings in .DS_Store; on macOS that file is window dressing, not a deliverable.
$ignoredNames = @()
if ($IsMacOS) { $ignoredNames = @('.DS_Store') }

function Add-Issue {
    param(
        [Parameter(Mandatory = $true)][string]$Code,
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Message
    )
    $issues.Add([pscustomobject]@{ Code = $Code; Path = $Path; Message = $Message })
}

if (-not (Test-Path -LiteralPath $outputPath -PathType Container)) {
    throw "OutputRoot not found: $outputPath"
}

$rootItems = @(Get-ChildItem -LiteralPath $outputPath -Force | Where-Object { $_.Name -notin $ignoredNames })
foreach ($item in $rootItems) {
    if (-not $item.PSIsContainer) {
        Add-Issue -Code 'ROOT_FILE' -Path $item.FullName -Message '输出根目录只允许日期文件夹。'
    } elseif ($item.Name -notmatch '^\d{4}-\d{2}-\d{2}$' -and $item.Name -notmatch '^\d{8}$') {
        Add-Issue -Code 'DATE_NAME' -Path $item.FullName -Message '新日期目录必须命名为 YYYY-MM-DD；旧版 YYYYMMDD 目录保留。'
    }
}
# Legacy YYYYMMDD folders retain their existing layout; validate new YYYY-MM-DD folders only.
$dateDirs = @($rootItems | Where-Object { $_.PSIsContainer -and $_.Name -match '^\d{4}-\d{2}-\d{2}$' } | Sort-Object Name)
$videoCount = 0
foreach ($dateDir in $dateDirs) {
    $dateItems = @(Get-ChildItem -LiteralPath $dateDir.FullName -Force | Where-Object { $_.Name -notin $ignoredNames })
    $sequences = [System.Collections.Generic.List[int]]::new()
    foreach ($item in $dateItems) {
        if ($item.PSIsContainer) {
            Add-Issue -Code 'DATE_SUBDIRECTORY' -Path $item.FullName -Message '日期目录下直接存放视频，不创建主题子目录。'
            continue
        }
        if ($item.Extension -ine '.mp4') {
            Add-Issue -Code 'UNEXPECTED_FILE' -Path $item.FullName -Message '日期目录只存放成品 MP4；封面和工程文件保存在工作区。'
            continue
        }
        $videoCount++
        $match = [regex]::Match($item.Name, '^(\d+)\.(.+)，(.+)\.mp4$', [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
        if (-not $match.Success) {
            Add-Issue -Code 'VIDEO_NAME' -Path $item.FullName -Message '视频名必须为 序号.封面主标题，封面副标题.mp4。'
            continue
        }
        $sequence = [int]$match.Groups[1].Value
        $sequences.Add($sequence)
        if ($match.Groups[2].Value -notmatch '[\p{IsCJKUnifiedIdeographs}]') {
            Add-Issue -Code 'VIDEO_NOT_CHINESE' -Path $item.FullName -Message '封面主标题必须包含中文。'
        }
    }
    $ordered = @($sequences | Sort-Object)
    for ($index = 0; $index -lt $ordered.Count; $index++) {
        $expected = $index + 1
        if ($ordered[$index] -ne $expected) {
            Add-Issue -Code 'SEQUENCE_GAP' -Path $dateDir.FullName -Message "视频序号应从 1 连续排列；期望 $expected，实际 $($ordered[$index])。"
            break
        }
    }
}

$result = [pscustomobject]@{
    Passed = $issues.Count -eq 0
    OutputRoot = $outputPath
    DateDirectoryCount = $dateDirs.Count
    VideoCount = $videoCount
    IssueCount = $issues.Count
    Issues = @($issues)
}

$result | ConvertTo-Json -Depth 5
if ($issues.Count -gt 0) {
    exit 2
}
