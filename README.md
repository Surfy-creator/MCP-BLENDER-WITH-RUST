# bmcp — a secure, token-lean Blender MCP in Rust

bmcp lets Claude (or any MCP client) model in Blender: read the scene, build and edit objects,
materials, modifiers and meshes, import and export, render, look at the view, and — only if you
allow it in Blender — run Python. One Rust binary is the MCP server, the CLI and the headless
runner; a small Blender extension is the link inside Blender.

![bmcp driving a live Blender: a crate built through MCP, the bmcp panel in the sidebar](dossier/media/live-gui-crate.jpg)

## Why

**Context cost.** An MCP client sends the server's tool definitions with every request of a
conversation. Rebuilt from the community server's source (see [docs/04](docs/04_Comparison-community_v1.md)
for the method; computed from source, the community server was never run):

| Per conversation | Community blender-mcp 2.6.7 | bmcp |
|---|---:|---:|
| Tool definitions (Claude Code) | 30,981 B, 13 tools | 1,336 B, 5 tools |
| Server instructions | 1,908 B | 190 B |
| **Total** | **≈ 8,200 tokens** | **≈ 380 tokens (21.6× less)** |

A reference modelling session from a cold start (help calls included: three primitives, three
materials, an image texture, a move, a scene read, a render) costs **2,840 B** of tool input and
output in total. Operations go in batches (`ops`), the details of each op are fetched on demand
(`help`), images go to files unless asked inline.

**Safety.** The community server's known CVE classes are closed by design:

| Class | bmcp |
|---|---|
| Arbitrary code from any local process (unauthenticated socket) | Loopback only, ephemeral port, mutual HMAC handshake bound to both nonces and roles; length-prefixed, capped frames; nothing runs before both sides prove the session key |
| Code execution through a tool | `py` is **off by default**; off / ask / on is set only in Blender's add-on preferences, never over the socket; every call, refused ones included, is logged before it runs |
| File read/write anywhere (path traversal, linked files) | Every path is resolved (symlinks, junctions) and confined to allowed folders; UNC, device and drive-relative paths refused; a glTF's buffers and images and an OBJ's material files must sit in allowed folders too, and material files may not name network paths (`\\host`, `//host`; a drive letter mapped to a share is not detected) (an OBJ is imported from a copy that names only checked material files); other external references of loaded files are stripped after loading (an FBX's textures, and local textures an OBJ's material files name, are opened first) |
| Network exposure, telemetry, downloads | No HTTP, URL or telemetry code in bmcp or the extension (checked by the gate) |

The threat model is in [docs/02](docs/02_Specification_v1.md).

## Install

Requires Blender 5.0 or later (tested on 5.3.1) and, to build, Rust 1.88+.

```sh
cargo build --release              # target/release/bmcp(.exe)
bmcp install                       # finds Blender, installs and enables the extension
claude mcp add -s user bmcp -- "<path to bmcp>" mcp   # printed by bmcp install
bmcp doctor                        # Blender, extension enabled, sessions, ping, Claude Code
```

`bmcp install --blender <blender.exe>` picks a given Blender. Open Blender: the extension starts
listening on its own; the 3D view sidebar has a **bmcp** tab with the port, clients and the
Python mode.

## Tools

| Tool | Does |
|---|---|
| `scene` | Reads the scene: summary by default; `fields`, `filter`, `limit`, `since` (only what changed) |
| `ops` | Runs a batch `[[op, {args}], …]` as one undo step: add, mesh, del, dup, rename, xf, parent, coll, sel, mat, tex, mod, tri, hull, normals, apply, uv, prop, save, open, import, export, render |
| `look` | Picture of the 3D view (a Workbench render headless) saved to a file; `inline:true` returns the JPEG |
| `py` | Python in Blender, only if enabled there; data comes back in `result` |
| `help` | The op list, or one op's arguments |

`bmcp mcp --compat` adds the community and Blender Lab tool names (`execute_blender_code`,
`get_scene_info`, `get_object_info`, `get_viewport_screenshot`, …) mapped onto these, for
skills written against them (2,731 B of definitions).

The CLI gives the same output: `bmcp scene`, `bmcp ops '{"ops":[["add",{"type":"cube"}]]}'`,
`bmcp help '{"op":"mat"}'`. `bmcp headless [--blender <exe>] [--py on]` serves a background Blender (with
the add-on embedded in bmcp) that ends with bmcp.

## Python (`py`)

Off by default. In Blender: *Edit › Preferences › Add-ons › bmcp › Python*:

- **Off** — every call is refused.
- **Ask** — each call opens a dialog showing the whole code (wrapped, invisible and look-alike
  characters spelled out); it runs only after you tick *I have read all of it* and click *Run*.
  Enter alone refuses. A refusal blocks new requests for 10 s. The log is never saved into
  your .blend files.
- **On** — runs every call with your rights. Only for sessions you trust.

The record is `py-log.txt` in bmcp's folder (`%LOCALAPPDATA%\bmcp` on Windows,
`~/.local/state/bmcp` elsewhere), append-only, with three old files kept.

## Files

Paths are relative to the work folder (`<bmcp home>/work`, or `BMCP_WORK`). Allowed folders:
the work folder, bmcp's temp folder and the folder of the open .blend. Everything else is refused.

## Development

`BLENDER_EXE=<blender> bash scripts/gate.sh` runs the whole gate: fmt, clippy, Rust tests,
add-on tests inside Blender, Blender integration tests, cargo audit and the no-egress check.
CI runs it on Linux and Windows, without the steps that need Blender. Layout and rules: [CLAUDE.md](CLAUDE.md). User guide:
[docs/05](docs/05_User-guide_v1.md). Delivery dossier: [dossier/](dossier/README.md).

## Licenses

The Rust code is MIT OR Apache-2.0 ([LICENSE-MIT](LICENSE-MIT),
[LICENSE-APACHE](LICENSE-APACHE)). The Blender extension (`addon/`, also embedded in the binary
for `bmcp install`) is GPL-3.0-or-later ([addon/bmcp/LICENSE](addon/bmcp/LICENSE)), as Blender
requires of extensions; the text ships inside the extension and inside the binary. bmcp is a
clean-room implementation: no code comes from the community blender-mcp (GPL-3.0).
