# bmcp 0.1.0 — delivery dossier

## Overview

bmcp replaces the community Blender MCP with a Rust server that costs about 21× less context
per conversation and closes the community server's CVE classes by design. It gives an MCP
client five tools (`scene`, `ops`, `look`, `py`, `help`), a batch of ops being one undo step in
Blender. Usage: [README](../README.md), [user guide](../docs/05_User-guide_v1.md).

## Architecture

```text
Claude Code ──stdio JSON-RPC──▶ bmcp (Rust)                        Blender (GUI or background)
                                 ├─ mcp      5 tools (+7 --compat)  extension `bmcp` (Python)
                                 ├─ tools    shared with the CLI    ├─ server  loopback socket,
                                 ├─ session  session files ◀───────────────── one file per process
                                 ├─ bridge ──TCP 127.0.0.1, ephemeral port──▶ HMAC handshake,
                                 │           mutual HMAC, capped frames        capped frames
                                 ├─ headless background Blender     ├─ ops/edits/files/props/scene
                                 └─ install  install, doctor        │   run on Blender's main thread
                                                                    ├─ pyexec  off / ask / on, log
                                                                    └─ ui      panel, prefs, dialog
```

- The session key is created by Blender at start and written to a session file only the user
  can read; bmcp and the extension prove it to each other (HMAC over role and both nonces)
  before any command.
- Requests are queued to Blender's main thread; `bpy` is never touched from the socket thread.
- Paths are confined on Blender's side, against roots that come from Blender, never from the
  request.

Design and threat model: [docs/02](../docs/02_Specification_v1.md). Plan:
[docs/03](../docs/03_Sprint-Plan.md). Landscape: [docs/01](../docs/01_Landscape.md).

## Batches

| Batch | Content | PR |
|---|---|---|
| B1 | Bridge: session files, HMAC handshake, frames, Blender server | #1 |
| B2 | MCP stdio server, 5 tools, CLI | #1 |
| B3 | Ops (objects, materials, modifiers, mesh, UV, files, render), scene reads, look | #2 |
| — | Measured comparison with the community MCP | #3 |
| B4 | Gated Python (off / ask / on, log), install, doctor, `--compat`, headless lifetime | #4 |
| B5 | Image textures, audit lows, reference scenario, live GUI run, README, guide, dossier | #5 |

## Proofs

| Goal item | Evidence (command → result) |
|---|---|
| Bridge | `cargo test` (proto, session, bridge) + `addon/tests/test_server.py`: unauthenticated client, forged server, reflected proof, oversized and malformed frames run nothing |
| CVE classes | `py` off by default and set only in preferences (`tests_bpy/test_py.py`); path confinement tests (traversal, absolute, UNC, junction); gate step `no-egress` |
| MCP, 5 tools | tools/list 1,336 B, instructions 190 B (`bmcp mcp`); `--compat` 2,731 B |
| Ops, one undo step | `tests/blender.rs` against Blender 5.3.1; one Ctrl+Z removed a whole batch in a GUI Blender (B3) |
| Scene, look | factory summary 122 B; viewport capture in the GUI, Workbench headless |
| CLI, compat, skill workflow | live run below |
| Reference scenario | `cargo test --test blender reference_scenario_bytes -- --ignored --nocapture` → T4 2,840 B |
| Install, doctor | `install_then_doctor_in_a_temp_profile`; on the delivery PC `bmcp doctor` all `ok` |

### Live GUI run (2026-12-20)

A windowed Blender 5.3.1 on a temporary profile, bmcp installed with `bmcp install` (validate,
build, install, enable). Python was set to *On* in that profile's add-on preferences by a
start-up script for the demo (the user's own profile stays *Off*). A client then drove it
through `bmcp mcp --compat`, following the blender-skills MCP workflow: list tools, audit,
baseline screenshot, build with `execute_blender_code`, query, texture, look, screenshot,
thumbnail, save.

```text
initialize 478 B; tools/list 12 tools
get_scene_info               in 2 B     out 120 B   3 objects
get_viewport_screenshot      in 17 B    out 165 B   + JPEG 480x270
execute_blender_code         in 1869 B  out 24 B    {"objects":9,"tris":108}  collections, crate, 8 iron bands, 2 materials
get_object_info              in 27 B    out 137 B   SM_Crate … MAT_Wood Bevel 8 verts 12 tris
ops [tex]                    in 59 B    out 33 B    wood.png -> MAT_Wood.color
look                         in 26 B    out 108 B   512x288 to file
get_objects_summary          in 2 B     out 510 B   10 objects with dimensions
get_viewport_screenshot      in 17 B    out 165 B   + JPEG 480x270
render_thumbnail_to_path     in 27 B    out 35 B    crate_thumb.png
execute_blender_code (save)  in 198 B   out 68 B    crate.blend
```

![The crate in the viewport, the bmcp panel: port, 0 clients after the run, Python: on, last log line](media/live-gui-crate.jpg)

This run found two defects, both fixed in B5: `bmcp install` left the extension disabled on a
fresh profile (`install-file --enable` does not save preferences; `doctor` now checks *enabled*),
and `get_object_info` did not take the `object_name` argument older community versions used.

## Quality and security

Each batch was verified by an independent agent that did not see the author's assessment.

| Batch | Function | Code quality | Security | Workspace | Verdict |
|---|---:|---:|---:|---:|---|
| B4 first pass | 6 | 7 | 4 | 9 | block (Ask dialog could hide code) |
| B4 after fixes | 9 | 8 | 8 | 9 | continue |
| Final (B5) | see below | | | | |

Final audit: see [quality and security report](04_Quality-security-report.md).

## Residual risks

- A real mouse click on *Run* and *Cancel* in the Ask dialog was tested through Blender's event
  queue, not by a human hand; the 300 s client timeout was tested with a short timeout.
- `py` in *On* mode runs any code with the user's rights: by design, for trusted sessions only.
- The headless stop after 5 s may cut a save or export that is still writing.
- Tested on Windows 11; Linux and macOS run the non-Blender tests in CI only.
