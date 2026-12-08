# Start optional local GPU 3D Studio Service (default http://127.0.0.1:8866)
# Set $env:SPRAYLAND_STUDIO_HOME to store model weights on a secondary drive.
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$StudioHome = if ($env:SPRAYLAND_STUDIO_HOME) { $env:SPRAYLAND_STUDIO_HOME } else { Join-Path $HOME ".sprayland-studio" }
$VenvPython = Join-Path $StudioHome ".venv\Scripts\python.exe"
$ServerScript = Join-Path $PSScriptRoot "spray_3d_studio_server.py"

if (-not (Test-Path $VenvPython)) {
    throw "Studio venv not found at $VenvPython. Create it first or set SPRAYLAND_STUDIO_HOME."
}

$env:SPRAYLAND_STUDIO_HOME = $StudioHome
$env:HF_HUB_DISABLE_XET = "1"
$env:HY3DGEN_MODELS = Join-Path $StudioHome "hy3d_models"
$env:HF_HOME = Join-Path $StudioHome "hf_cache"
$env:TORCH_HOME = Join-Path $StudioHome "torch_cache"
$env:U2NET_HOME = Join-Path $StudioHome "u2net_cache"
$env:SPRAYLAND_HY3D_DIR = Join-Path $StudioHome "Hunyuan3D-2"
if (-not $env:SPRAYLAND_STUDIO_HOST) { $env:SPRAYLAND_STUDIO_HOST = "127.0.0.1" }
if (-not $env:SPRAYLAND_STUDIO_PORT) { $env:SPRAYLAND_STUDIO_PORT = "8866" }

Set-Location $RepoRoot
& $VenvPython $ServerScript
