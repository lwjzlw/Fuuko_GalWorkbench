param(
    [string]$Package = '',
    [string]$Destination = ''
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
if (!$Destination) { $Destination = Join-Path $root 'host' }
$icon = Join-Path $root 'code\gal_ui\app.ico'
if (!(Test-Path -LiteralPath $icon -PathType Leaf)) { throw 'Missing code/gal_ui/app.ico' }
$version = '1.0.4191.47'
$expected = 'F492BBF547D0DA329553B6727435B677579B1E9F91CC9E4A1AD029366D5F23D0'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (!(Test-Path -LiteralPath $compiler)) { throw 'Missing .NET Framework x64 C# compiler.' }
$stage = Join-Path ([IO.Path]::GetTempPath()) ('gal-desktop-build-' + [guid]::NewGuid().ToString('N'))
$files = [ordered]@{
    'Microsoft.Web.WebView2.Core.dll' = 'lib/net462/Microsoft.Web.WebView2.Core.dll'
    'Microsoft.Web.WebView2.WinForms.dll' = 'lib/net462/Microsoft.Web.WebView2.WinForms.dll'
    'WebView2Loader.dll' = 'runtimes/win-x64/native/WebView2Loader.dll'
    'WebView2-LICENSE.txt' = 'LICENSE.txt'
}
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    if (!$Package) {
        $Package = Join-Path $stage 'webview2.nupkg'
        Invoke-WebRequest -UseBasicParsing -Uri "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$version/microsoft.web.webview2.$version.nupkg" -OutFile $Package
    }
    if ((Get-FileHash -LiteralPath $Package -Algorithm SHA256).Hash -ne $expected) {
        throw 'Unexpected WebView2 SDK package hash.'
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead((Get-Item -LiteralPath $Package).FullName)
    try {
        foreach ($name in $files.Keys) {
            $entry = $zip.GetEntry($files[$name])
            if (!$entry) { throw "Missing WebView2 file: $name" }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, (Join-Path $stage $name))
        }
    } finally { $zip.Dispose() }
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'GalWorkbench.exe.config') -Destination $stage
    $exe = Join-Path $stage 'GalWorkbench.exe'
    & $compiler /nologo /target:winexe /platform:x64 /optimize+ /utf8output /codepage:65001 "/out:$exe" "/win32icon:$icon" "/win32manifest:$(Join-Path $PSScriptRoot 'app.manifest')" `
        /r:System.dll /r:System.Core.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.Web.Extensions.dll `
        "/r:$(Join-Path $stage 'Microsoft.Web.WebView2.Core.dll')" "/r:$(Join-Path $stage 'Microsoft.Web.WebView2.WinForms.dll')" `
        (Join-Path $PSScriptRoot 'GalWorkbench.cs')
    if ($LASTEXITCODE -ne 0) { throw "Compilation failed ($LASTEXITCODE)." }
    New-Item -ItemType Directory -Path $Destination -Force | Out-Null
    foreach ($file in @($files.Keys) + @('GalWorkbench.exe.config', 'GalWorkbench.exe')) {
        Copy-Item -LiteralPath (Join-Path $stage $file) -Destination $Destination -Force
    }
    Write-Output "Built Windows x64 host in $Destination (WebView2 SDK $version)."
} finally {
    # Only our six known build files and optional downloaded package.
    foreach ($name in @($files.Keys) + @('GalWorkbench.exe.config', 'GalWorkbench.exe', 'webview2.nupkg')) {
        $p = Join-Path $stage $name
        if (Test-Path -LiteralPath $p -PathType Leaf) { Remove-Item -LiteralPath $p }
    }
    [IO.Directory]::Delete($stage, $false)
}
