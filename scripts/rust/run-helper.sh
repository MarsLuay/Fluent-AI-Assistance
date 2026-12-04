#!/usr/bin/env sh
set -eu

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repo=$(CDPATH= cd -- "$script_dir/../.." && pwd)
workspace="$repo/scripts/rust"
manifest="$workspace/Cargo.toml"
target="$workspace/target"
vault_root=$(CDPATH= cd -- "$repo/../.." && pwd)
shared="$vault_root/libraries/rust-build/build.sh"
mode=${RUST_BUILD_PROFILE:-dev}

case "$mode" in
    dev|build|fast-build|uninstall) ;;
    *) echo "RUST_BUILD_PROFILE must be dev, build, fast-build, or uninstall." >&2; exit 2 ;;
esac

if [ "$mode" = uninstall ]; then
    if [ -f "$shared" ]; then
        if [ -d "$target" ]; then
            sh "$shared" --register-cargo-target "$target" --workspace "$workspace" || {
                echo "Cargo target ownership could not be verified; no cache was removed." >&2
                exit 1
            }
        fi
        sh "$shared" --uninstall --workspace "$workspace" --target-dir "$target"
    else
        "${CARGO:-cargo}" clean --manifest-path "$manifest" --target-dir "$target"
    fi
    echo "Removed only the Rust helper Cargo cache; Python and MCP state were preserved."
    exit 0
fi

if [ -f "$shared" ]; then
    sh "$shared" "--$mode" --workspace "$workspace" --target-dir "$target" \
        --package fluent-assistance-tools --bin fluent-assistance-tools --locked --no-sync
    if ! sh "$shared" --register-cargo-target "$target" --workspace "$workspace"; then
        echo "Warning: Cargo target was not adopted for shared cache cleanup." >&2
    fi
else
    if [ "$mode" = fast-build ]; then
        echo "fast-build requires the ObsidianNotes libraries/rust-build checkout." >&2
        exit 2
    fi
    if [ "$mode" = build ]; then
        "${CARGO:-cargo}" build --release --locked --manifest-path "$manifest" \
            --target-dir "$target" --bin fluent-assistance-tools
    else
        "${CARGO:-cargo}" build --locked --manifest-path "$manifest" \
            --target-dir "$target" --bin fluent-assistance-tools
    fi
fi

case "$mode" in
    dev) profile=debug ;;
    build) profile=release ;;
    fast-build) profile=rust-build-fast-release/release ;;
esac
executable="$target/$profile/fluent-assistance-tools"
if [ ! -x "$executable" ]; then
    echo "Build succeeded but helper executable is missing or not executable: $executable" >&2
    exit 1
fi
cd "$repo"
exec "$executable" "$@"
