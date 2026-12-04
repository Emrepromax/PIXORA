$ErrorActionPreference = 'Stop'
$Project = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Project
python -m PyInstaller --noconfirm --clean pixora.spec
if ($LASTEXITCODE -ne 0) { throw 'PIXORA ana uygulamas� derlemesi ba�ar�s�z oldu.' }
$ShimBuild = Join-Path $Project 'build\ffmpegshim'
New-Item -ItemType Directory -Force $ShimBuild | Out-Null
python -m PyInstaller --noconfirm --clean --onefile --console --name ffmpeg --workpath $ShimBuild --specpath $ShimBuild ffmpegshim.py
if ($LASTEXITCODE -ne 0) { throw 'FFmpeg stream muxer derlemesi ba�ar�s�z oldu.' }
Copy-Item -LiteralPath (Join-Path $Project 'dist\ffmpeg.exe') -Destination (Join-Path $Project 'dist\ffprobe.exe') -Force
$CompilerCandidates = @('C:\Program Files\Inno Setup 7\ISCC.exe', 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe')
$Compiler = $CompilerCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Compiler) { $Compiler = (Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source }
if (-not $Compiler) { throw 'Inno Setup 6 veya 7 bulunamad�.' }
& $Compiler installer.iss
if ($LASTEXITCODE -ne 0) { throw 'PIXORA installer derlemesi ba�ar�s�z oldu.' }
Write-Host "Build tamamland�: $Project\dist\PIXORA-Setup-0.3.0.exe"
