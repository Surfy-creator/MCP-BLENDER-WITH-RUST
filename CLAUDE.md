<!-- reviewed 2026-12-20 · claude-opus-5-5 · project-pipeline 2.31.0 -->
# bmcp — secure, token-lean Blender MCP in Rust

Rust binary `bmcp` (MCP stdio server + CLI + headless runner) ⇄ thin Python Blender extension.
Spec: `docs/02_Specification_v1.md`. Plan: `docs/03_Sprint-Plan.md`.

## Layout
- `src/` — Rust crate `bmcp` (lib + bin): `mcp` (stdio JSON-RPC), `tools` (the 5 tools, shared
  with the CLI), `compat` (`--compat` names), `proto` (framing, HMAC handshake), `session`
  (session files), `bridge` (authenticated client), `headless` (Blender command), `install`
  (Blender discovery, `install`, `doctor`; embeds `addon/bmcp`), `main.rs` (CLI).
- `tests/` — Rust integration tests; those needing Blender are `#[ignore]` and read `BLENDER_EXE`.
- `addon/bmcp/` — Blender extension (`blender_manifest.toml`, Python). Tests: `addon/tests/`.
- `docs/` — numbered docs `NN_Subject[_vN].md`. `dossier/` — delivery dossier.
- `scripts/` — `gate.sh`, the batch gate. `.github/workflows/ci.yml` runs it on Linux and Windows.
- Scratch never in the repo (`.pipeline/scratch/` is private and git-ignored).

## Commands
- Gate (read its last line `GATE pass|fail …`): `BLENDER_EXE=<blender.exe> bash scripts/gate.sh`
  — fmt, clippy -D warnings, Rust tests, add-on tests (Blender's Python), Blender integration
  tests, cargo audit, no-egress grep.
- Headless Blender serving bmcp: `bmcp headless --blender <exe> --addon addon [--py on|off]`
- Install the add-on into Blender / check the setup: `bmcp install`, `bmcp doctor`
  (test against a temporary profile: `BLENDER_USER_RESOURCES=<temp dir>`)

## Hard rules
- Security: loopback only, mutual HMAC before any command, length-prefixed capped frames,
  `py` off by default and never switchable over the socket, every path confined to allowed roots,
  no HTTP/URL/telemetry code anywhere. `bpy` only on Blender's main thread.
- Tokens: every new tool/op/output is measured in bytes; keep descriptions to one line; lists
  have limits; images go to files unless asked inline.
- Clean-room: never copy code from the community blender-mcp (GPL-3.0).
- Public repo: no local paths, machine names or personal data in committed files.
- Licenses: Rust code MIT OR Apache-2.0; add-on GPL-3.0-or-later (Blender extensions).

<!-- pipeline:start -->
## Pipeline mode
If `.pipeline/PIPELINE.md` exists and says `Mode: ACTIVE`, every request in this repository runs
through the `project-pipeline` skill (plugin project-pipeline): read that file first, continue
from its `Now` block, and update it after each step. `/pipeline off` ends the mode.
`.pipeline/` is private and git-ignored: never commit it.
<!-- pipeline:end -->
