<#
Compile PC matching candidates with a chosen MSVC toolset.

  powershell -ExecutionPolicy Bypass -File tools\pc\build_candidates.ps1 [-Toolset 14.42] [-Arch x64|x86] [-Flags pc\flags\x64.txt]

Run from the repository root. Finds Visual Studio with vswhere, loads the requested toolset
with vcvarsall -vcvars_ver, and compiles every pc\candidates\*.cpp to
build\pc\<toolset>\<arch>\<name>.obj, writing the exact command and the cl.exe/c2.dll hashes
to build\pc\<toolset>\<arch>\build_log.txt so a result can be reproduced.
#>
param(
    [string]$Toolset = "14.42",
    [ValidateSet("x64", "x86")][string]$Arch = "x64",
    [string]$Flags = ""
)
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
if (-not $Flags) { $Flags = Join-Path $root "pc\flags\$Arch.txt" }
$vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
if (-not (Test-Path $vswhere)) { throw "vswhere.exe not found; install Visual Studio 2022 or its Build Tools" }
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw "No Visual Studio with C++ tools found" }
$vcvars = Join-Path $vs "VC\Auxiliary\Build\vcvarsall.bat"
$toolsDir = Join-Path $vs "VC\Tools\MSVC"
$have = Get-ChildItem $toolsDir -Directory | Where-Object { $_.Name -like "$Toolset.*" } | Select-Object -First 1
if (-not $have) {
    $list = (Get-ChildItem $toolsDir -Directory).Name -join ", "
    throw "Toolset $Toolset is not installed (have: $list). Add 'MSVC v143 - VS 2022 C++ x64/x86 build tools (v$Toolset...)' in the Visual Studio Installer."
}
$vcArch = if ($Arch -eq "x64") { "x64" } else { "x64_x86" }
$out = Join-Path $root "build\pc\$Toolset\$Arch"
New-Item -ItemType Directory -Force -Path $out | Out-Null
$flagText = ((Get-Content $Flags | Where-Object { $_ -and -not $_.StartsWith("#") }) -join " ").Trim()
$log = Join-Path $out "build_log.txt"
"toolset $($have.Name) arch $Arch" | Set-Content $log
"flags $flagText" | Add-Content $log
foreach ($bin in @("cl.exe", "c1xx.dll", "c2.dll")) {
    $p = Join-Path $have.FullName "bin\Hostx64\$Arch\$bin"
    "$bin sha256 $((Get-FileHash $p -Algorithm SHA256).Hash.ToLower())" | Add-Content $log
}
$sources = Get-ChildItem (Join-Path $root "pc\candidates") -Filter *.cpp
foreach ($src in $sources) {
    $obj = Join-Path $out ($src.BaseName + ".obj")
    $cmd = "`"$vcvars`" $vcArch -vcvars_ver=$Toolset >nul && cl.exe $flagText /Fo`"$obj`" `"$($src.FullName)`""
    "cl $flagText $($src.Name)" | Add-Content $log
    cmd /c $cmd
    if ($LASTEXITCODE -ne 0) { throw "cl.exe failed on $($src.Name)" }
}
Write-Host "Built $($sources.Count) candidate(s) into $out"
