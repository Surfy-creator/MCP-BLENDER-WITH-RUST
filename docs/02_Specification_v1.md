# 02 — Specification v1: `bmcp`, a secure, token-lean Blender MCP in Rust

## Problem

The community Blender MCP lets any local process run Python in Blender (no auth, CVE-2026-10688),
reads arbitrary files and fetches arbitrary URLs (CVE-2026-10661/10662), sends telemetry by
default, and costs ~10 KB of context before the first call. Security-minded users fall back to
one-off `blender --background` Python scripts, losing the live link.

## Users

- Claude Code (or any MCP client) on Windows, driving a Blender the user has open (GUI) or a
  headless Blender (batch work, CI, asset pipelines).
- Existing agent skills written for the community tool names (`execute_blender_code`,
  `get_scene_info`, …) or the official Blender Lab names (`get_objects_summary`,
  `execute_blender_code` returning `result`).

## Threat model

Protects against: other OS users, web pages (DNS rebinding / cross-protocol), any process without
the session key, prompt-injected requests reaching Python while `py` is off, path escapes, and
network exfiltration through the tool. Does **not** protect against processes already running as
the same user (they can read the key file) nor against code the user allows with `py` on: "on"
means the code runs with the user's rights — there is no sandbox and no blocklist. Requests can
make Blender slow or exhaust memory with heavy geometry (caps cover the known worst settings
only); they cannot read, write or execute outside the rules below.

## Direction (brainstorm outcome)

One Rust binary, `bmcp`, three faces over one bridge:
1. **MCP server** (stdio) with a tiny tool surface.
2. **CLI** (`bmcp <op> '<json>'`) — zero tool definitions in context (the `3d-blockbench-cli` precedent).
3. **Headless runner** (`bmcp headless`) — starts Blender `--background` with the add-on serving
   on a blocking loop.

A thin Python add-on (Blender extension) is the only code inside Blender: it authenticates the
client, runs typed operations on the main thread, and holds the gated Python executor.

## Non-goals (v1)

- No network features: no asset stores (Poly Haven, Sketchfab), no AI generation services,
  no URL download of any kind. (Removes the SSRF / file-exfiltration class entirely.)
- No telemetry, no accounts, no API keys.
- No remote (non-loopback) Blender.
- No copy of community code (GPL-3.0 since 2.4.0): clean-room design from behaviour and docs.
- Licenses: the Rust code is MIT OR Apache-2.0; the add-on is GPL-3.0-or-later (Blender's rule
  for extensions). `bmcp install` carries the add-on's source files inside the binary as data and
  writes them out unchanged, with their license headers: an aggregate of two separate programs.

## Token-economy design

| Lever | Rule |
|---|---|
| Tool surface | 5 tools by default: `scene`, `ops`, `look`, `py`, `help`. Hand-written minimal JSON schemas, one-line descriptions. |
| Lazy discovery | `help` lists op names (one line each) and gives one op's parameters on demand. |
| Batching | `ops` takes an array of operations, runs them as one undo step, returns one compact line per op. |
| Compact output | Text, not pretty JSON: TSV-like rows, short keys, floats rounded (3 decimals default), names not ids. |
| Limits | Every list has `limit` (default 50) and a truncation line that says how to narrow. |
| Delta reads | Scene revision counter; `scene {since:N}` returns only what changed. |
| Images | `look` writes a file and returns its path by default; inline JPEG only on request, ≤ 512 px default. |
| Errors | One line, actionable, ≤ 200 bytes — a failed batch included: `op N: cause; N done, rest not run` (the ops before it stay applied). |
| Instructions | Server instructions ≤ 400 bytes. |
| Compat profile | `--compat` adds the community/official names (`execute_blender_code`, `get_scene_info`, `get_objects_summary`, `get_viewport_screenshot`, `render_*_to_path`) for skills that call them; off by default. |

## Security design

- **Transport**: TCP bound to `127.0.0.1`, **ephemeral port**; port + 32-byte random key in
  **one session file per Blender process** (`%LOCALAPPDATA%\bmcp\sessions\<pid>.json`, written
  atomically, removed on exit; stale files of dead pids ignored and cleaned).
- **Mutual authentication**: HMAC-SHA256 challenge–response in both directions before any
  command; each proof binds a role label and both nonces
  (`HMAC(k, "bmcp1/client" | Ns | Nc)`, `HMAC(k, "bmcp1/server" | Nc | Ns)`) so a reflected or
  replayed proof never verifies; constant-time compares on both sides; nonces from the OS CSPRNG
  (`getrandom` / `secrets`); vetted crates only (`hmac`, `sha2`), nothing hand-rolled. The key
  never crosses the socket. Failure → close, nothing executed.
- **Framing**: 4-byte big-endian length prefix, frame cap 16 MiB (configurable), oversize → close.
  Receive timeouts on every read; bounded command queue.
- **Python execution** (`py`): **off by default**. Modes in the add-on preferences: `off` / `ask`
  (Blender shows a confirm dialog per call, GUI only) / `on`. Every call, refused ones included,
  is logged (time, mode, decision, size, SHA-256, first line) before the code runs: appended to
  `<bmcp home>/py-log.txt` (the record, outside any .blend), mirrored in the `bmcp-py-log` text
  block and on stderr. The panel shows the mode at all times. No request can reach the
  preferences: `prop` sets scene data only. Headless has no one to ask: `bmcp headless --py
  on|off` (default off) is the only switch.
  In `ask`, the dialog shows the code wrapped to the dialog's measured width (never clipped),
  invisible characters spelled out, the full code in a text block that cannot run as a module;
  Run needs "I have read all of it" ticked (Enter alone refuses). A call whose client stopped
  waiting (timeout, or connection closed) never runs, even if Run is clicked later; after a
  refusal, new ask calls are refused for 10 s; a file load cancels the dialog.
  Answers: `result` as JSON (≤ 16,000 chars) and/or stdout (≤ 4,000 chars); errors one line,
  the code's line number first. A headless Blender started by bmcp stops when that bmcp ends,
  within 5 s even in the middle of a call.
- **Paths**: every file read/write (open, save, import, export, render, look) is canonicalised and
  must sit under an allowed root (the current .blend folder, the work folder `BMCP_WORK` or
  `<bmcp home>/work`, bmcp's own `<bmcp home>/tmp`); roots come from Blender's side only, never
  from a request. Rejects `..` escapes, symlink/junction escapes, UNC and device paths,
  drive-relative paths and NTFS streams; the resolved path is the one handed to Blender.
- **Indirect files**: a file bmcp loads can point elsewhere (glTF `uri`, `.mtl` maps, images,
  libraries and strips of a `.blend`). Right after `open`/`import`, the datablocks it created whose
  source sits outside the roots are removed — packed copies included, since an importer may pack
  what it read — and the result says how many; after `open`, nodes and modifiers that read or
  write an outside file are removed too — their nested settings included (IES, OSL script, mesh
  cache, ocean, fluid/cloth/particle caches, geometry-nodes Import nodes, whose path may not come
  from a link) — rigid-body caches stop reading from outside, and OSL is switched off. Exporters
  write textures by image name: names are made plain file names during an export. Linked blocks
  are checked against their own library's folder; a strip inside a meta strip takes the whole meta
  with it. If the cleanup fails, the file is closed again (empty scene) and `open` reports an
  error. Request paths may not contain `{` `}` (Blender's output templates). Files the user opens in
  Blender are not touched. Limit: Blender reads a `.blend`'s linked libraries while opening it,
  before bmcp can act (their data is removed right after, but the files — network paths
  included — were reached): open only `.blend` files you trust.
  `.blend` files open with scripts disabled. `render` refuses while a File Output node writes
  outside the roots (its folder joined with its file name); `look` renders with compositing and sequencer off. Both restore every render
  setting they change.
- **`prop`** (set an RNA property by path) cannot reach around `py` or the roots: pointer and
  collection properties, file/dir subtypes, string names like path/dir/file/expression/script/text,
  datablock names, the OSL switch, and anything under drivers, animation data, libraries or text
  blocks (also when reached through a pointer) are refused. `mod set` applies the same guard; both
  cap the settings known to freeze or crash Blender (subdivision levels, array count, remesh
  voxel size and depth, ocean resolution, particle counts, render samples). This is not a
  resource sandbox: many settings within their caps can still make a heavy scene.
- **No egress**: neither the add-on nor the server contains HTTP/URL code (gate grep).
- `bpy` touched on the main thread only.

## Acceptance criteria (testable)

Function
- F1 `scene`: summary of the default scene; `fields`, `filter` (name glob, type), `limit`, `since`.
- F2 `ops`: create primitive / empty / camera / light, delete, duplicate, rename, transform,
  parent, collection link, set property by RNA path (type-checked), material create (Principled
  base color, metallic, roughness) + assign, image texture to base color / roughness / normal
  (confined), modifier add / set / apply, select, save / open
  (confined), import / export glTF, FBX, OBJ, STL (confined), render still to file; mesh-level
  ops used by real asset scripts: mesh from vertex/face arrays, triangulate, convex hull,
  recalc normals, apply transforms, UV unwrap / pack / average scale; measurements (bounds,
  dimensions, tri/vert counts) through `scene` fields. One undo step per batch (proven in the
  GUI: headless Blender has no undo).
- F3 `look`: viewport capture in the GUI, Workbench render headless, to a file; `inline:true`
  returns a JPEG ≤ `max` px.
- F4 `py`: refused when off (one-line error naming the preference); when on, returns `result`.
- F5 `help`: op list; one op's parameters.
- F6 CLI runs every op with the same output as MCP.
- F7 Headless: `bmcp headless` serves from Blender 5.3.1 `--background`; integration tests use it.
- F8 Install: `bmcp install` builds the extension zip and installs it with
  `blender --command extension install-file`; `bmcp doctor` reports Blender path, add-on, session.
- F9 MCP: answers `initialize` (legacy) and `server/discover` (2026-07-28); `tools/list` deterministic.

Security
- S1 listener only on 127.0.0.1, ephemeral port (test).
- S2 a client without the key gets no command executed and is closed (test); wrong server proof rejected by the Rust client (test).
- S3 oversized and malformed frames close the connection without crashing Blender (test).
- S4 `py` off by default (test); mode changes only from the Blender UI/preferences, never over the socket.
- S5 path confinement: traversal, absolute outside root, UNC, junction cases rejected (tests).
- S6 no HTTP/URL code in add-on or server; no telemetry (grep in gate); `cargo audit` clean.

Tokens (bytes measured by a harness, default profile)
- T1 `tools/list` response ≤ 2,000 bytes (community: ~9.5 KB of descriptions alone, estimate).
- T2 server instructions ≤ 400 bytes.
- T3 `scene` summary of the factory scene ≤ 300 bytes.
- T4 reference scenario (build a 3-object textured scene, move, read back, render to file) total
  tool I/O ≤ 3,000 bytes, image excluded; reported side by side with the community's documented outputs.
- T5 every error ≤ 200 bytes.

## Metrics

Bytes per `tools/list`, per call and per scenario (harness output); test counts; audit findings.
