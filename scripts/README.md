# Rust helper CLI

The helper commands live in `scripts/rust/`. Install Rust/Cargo and Python
3.11 or newer, then run a command from the repository root with the platform
wrapper:

- Windows: `PowerShell -NoProfile -ExecutionPolicy Bypass -File scripts/rust/run-helper.ps1 <command>`
- macOS/Linux: `./scripts/rust/run-helper.sh <command>`

| Arguments | Replaces | Purpose |
|-----------|----------|---------|
| `install` | `install/install.ps1` | Create `.venv`, bootstrap Python packages, run install checks, write `.mcp/server-config.json` |
| `agent-brief --mode status` | `agent/agent-brief.py`, `agent/agent-brief.sh` | Print or resolve a short agent checklist |
| `mcp-smoke` | `mcp/smoke_mcp.py` | Verify the stdio MCP tools and resources |
| `check-shadow-instructions` | `test/check-shadow-instructions.py` | Detect tracked backup copies of instruction files |
| `test --suite fast` | `test/test-fast.ps1` | Run reader/worklist, protocol-builder, and fluentcoder tests |
| `test --suite mcp` | `test/test-mcp.ps1` | Run MCP gateway, self-test, and smoke checks |
| `test --suite simulator` | `test/test-simulator.ps1` | Run the FluentControl-gated simulator suite |
| `test --suite all` | `test/test-all.ps1`, `test/test-suite.ps1` | Run the full suite or select a suite |

The wrappers forward all arguments to the Rust helper. In the ObsidianNotes
checkout, RustBuild performs Cargo orchestration and cache ownership work. The
default profile is `dev`; set `RUST_BUILD_PROFILE=build` or
`RUST_BUILD_PROFILE=fast-build` to select another shared profile. Fast builds
require the shared checkout. Standalone clones retain a locked Cargo fallback
for `dev` and `build`. In PowerShell, set `$env:RUST_BUILD_PROFILE`; on
POSIX, prefix the command with `RUST_BUILD_PROFILE=...`.

Set `RUST_BUILD_PROFILE=uninstall` and run either wrapper to remove only the
Rust helper's verified Cargo target cache. This does not uninstall the Python
package, delete `.venv`, or remove MCP configuration. Agent brief options
include `--intent "..."` and `--resolve-only`; use the wrapper with `help` for
the command list. The MCP server and domain-specific Python APIs remain Python
components; the Rust helpers call them where that is the existing product
interface. This integration is scoped to the Rust helper binary, not every
Cargo invocation in the repository.
