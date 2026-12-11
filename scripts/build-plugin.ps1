<#
  build-plugin.ps1 - build the AniBridge plugin and (optionally) copy it into the game.
  Usage (from D:\AGaiani):
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-plugin.ps1            # build only
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-plugin.ps1 -Deploy    # build + copy to MOHS2\Mods\[plugs]AniBridge
  It searches the game folder for BepInEx.dll and UnityEngine.CoreModule.dll by itself.
  After the first -Deploy: in Mod Organizer press F5 and tick [plugs]AniBridge (one time).
#>
param(
    [string]$GamePath = "E:\uTorria\Downloads\MOHS2",
    [string]$RepoPath = "D:\AGaiani",
    [switch]$Deploy
)
$ErrorActionPreference = "Stop"
function Find-Dll([string]$name, [string]$pathMatch) {
    $f = Get-ChildItem -LiteralPath $GamePath -Recurse -Filter $name -File -ErrorAction SilentlyContinue |
         Where-Object { $_.FullName -match $pathMatch } | Select-Object -First 1
    if (-not $f) { throw "Not found: $name under $GamePath (pattern $pathMatch). Send this message to Claude." }
    return $f.FullName
}
if (-not (Get-Command dotnet -ErrorAction SilentlyContinue)) { throw "dotnet SDK not found in PATH" }
$bep = Find-Dll "BepInEx.dll" "core"
$unity = Find-Dll "UnityEngine.CoreModule.dll" "StudioNEOV2_Data"
Write-Host "BepInEx:  $bep"
Write-Host "Unity:    $unity"
$facade = Join-Path (Split-Path -Parent $unity) "UnityEngine.dll"
if (-not (Test-Path -LiteralPath $facade)) { throw "UnityEngine.dll not found next to CoreModule: $facade. Send this message to Claude." }
Write-Host "UnityEngine facade: $facade"
Set-Location -LiteralPath (Join-Path $RepoPath "aibridge")
dotnet build -c Release "-p:GamePath=$GamePath" "-p:BepInExDll=$bep" "-p:UnityCoreDll=$unity"
if ($LASTEXITCODE -ne 0) { throw "dotnet build failed. Send the error text to Claude." }
$dll = Join-Path (Get-Location) "bin\Release\net46\AniBridge.dll"
if (-not (Test-Path -LiteralPath $dll)) { throw "AniBridge.dll not produced: $dll" }
Write-Host "Built: $dll"
if ($Deploy) {
    $running = Get-Process -Name "StudioNEOV2" -ErrorAction SilentlyContinue
    if ($running) { throw "StudioNEOV2 запущена и держит AniBridge.dll: закройте Studio полностью (проверьте диспетчер задач) и повторите команду. Сборка уже готова: $dll" }
    $dst = Join-Path $GamePath "Mods\[plugs]AniBridge\BepInEx\plugins"
    New-Item -ItemType Directory -Force -Path $dst | Out-Null
    try { Copy-Item -LiteralPath $dll -Destination $dst -Force -ErrorAction Stop }
    catch { throw "Не удалось скопировать плагин ($($_.Exception.Message)). Закройте Studio и повторите." }
    Write-Host "Copied to: $dst"
    Write-Host "Next: Mod Organizer -> F5 -> tick [plugs]AniBridge (once), then start StudioNEOV2 via Mod Organizer."
}
