# Contributing

## Development

Windows (from the repository root):

```powershell
PowerShell -NoProfile -ExecutionPolicy Bypass -File scripts/rust/run-helper.ps1 install
PowerShell -NoProfile -ExecutionPolicy Bypass -File scripts/rust/run-helper.ps1 test --suite fast
PowerShell -NoProfile -ExecutionPolicy Bypass -File scripts/rust/run-helper.ps1 test --suite mcp
PowerShell -NoProfile -ExecutionPolicy Bypass -File scripts/rust/run-helper.ps1 test --suite simulator
PowerShell -NoProfile -ExecutionPolicy Bypass -File scripts/rust/run-helper.ps1 test --suite all
```

macOS/Linux:

```sh
./scripts/rust/run-helper.sh install
./scripts/rust/run-helper.sh test --suite fast
./scripts/rust/run-helper.sh test --suite mcp
./scripts/rust/run-helper.sh test --suite simulator
./scripts/rust/run-helper.sh test --suite all
```

Run `test-fast` before opening a pull request. Use the MCP, simulator, or all
suites when your change touches those areas.

Layout and interfaces: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Design rules

- Keep `fluent_pipeline` as the implementation and reusable Python API.
- Keep the CLI usable without MCP.
- Keep MCP thin: call the existing API instead of duplicating workflow logic.
- Do not expose arbitrary shell commands, driver installation, direct
  FluentControl database writes, or hardware movement through MCP.
- Add tests for new tool schemas, confirmation boundaries, and API delegation.
- Update README and `docs/MCP_TOOLS.md` when the interface changes.

## Pull requests

Keep changes focused, describe instrument or operator impact, and include the
commands used for verification.
