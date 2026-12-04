$ErrorActionPreference = "Stop"
$repo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\.."))
$workspace = Join-Path $repo "scripts\rust"
$manifest = Join-Path $workspace "Cargo.toml"
$target = Join-Path $workspace "target"
$vaultRoot = [IO.Path]::GetFullPath((Join-Path $repo "..\.."))
$shared = Join-Path $vaultRoot "libraries\rust-build\build.bat"
$mode = if ([string]::IsNullOrWhiteSpace($env:RUST_BUILD_PROFILE)) { "dev" } else { $env:RUST_BUILD_PROFILE.ToLowerInvariant() }

if ($mode -notin @("dev", "build", "fast-build", "uninstall")) {
    throw "RUST_BUILD_PROFILE must be dev, build, fast-build, or uninstall."
}

if ($mode -eq "uninstall") {
    if (Test-Path -LiteralPath $shared -PathType Leaf) {
        if (Test-Path -LiteralPath $target -PathType Container) {
            & $shared --register-cargo-target $target --workspace $workspace
            if ($LASTEXITCODE -ne 0) { throw "Cargo target ownership could not be verified; no cache was removed." }
        }
        & $shared --uninstall --workspace $workspace --target-dir $target
        if ($LASTEXITCODE -ne 0) { throw "Shared rust-build uninstall failed with exit code $LASTEXITCODE" }
    } else {
        & cargo clean --manifest-path $manifest --target-dir $target
        if ($LASTEXITCODE -ne 0) { throw "Cargo clean failed with exit code $LASTEXITCODE" }
    }
    Write-Host "Removed only the Rust helper Cargo cache; Python and MCP state were preserved."
    return
}

if (Test-Path -LiteralPath $shared -PathType Leaf) {
    & $shared "--$mode" --workspace $workspace --target-dir $target `
        --package fluent-assistance-tools --bin fluent-assistance-tools --locked --no-sync
    if ($LASTEXITCODE -ne 0) { throw "Shared rust-build failed with exit code $LASTEXITCODE" }
    & $shared --register-cargo-target $target --workspace $workspace
    if ($LASTEXITCODE -ne 0) { Write-Warning "Cargo target was not adopted for shared cache cleanup." }
} else {
    if ($mode -eq "fast-build") {
        throw "fast-build requires the ObsidianNotes libraries/rust-build checkout."
    }
    $cargoArgs = @("build", "--locked", "--manifest-path", $manifest, "--target-dir", $target,
        "--bin", "fluent-assistance-tools")
    if ($mode -eq "build") { $cargoArgs += "--release" }
    & cargo @cargoArgs
    if ($LASTEXITCODE -ne 0) { throw "Cargo build failed with exit code $LASTEXITCODE" }
}

$profileDirectory = switch ($mode) {
    "dev" { "debug" }
    "build" { "release" }
    "fast-build" { "rust-build-fast-release\release" }
}
$executable = Join-Path $target "$profileDirectory\fluent-assistance-tools.exe"
if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
    throw "Build succeeded but the helper executable was not found: $executable"
}
Set-Location $repo
& $executable @args
if ($LASTEXITCODE -ne 0) { throw "Rust helper exited with code $LASTEXITCODE" }
