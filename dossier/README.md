# bmcp 0.1.1 — delivery dossier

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
initialize 454 B; tools/list 12 tools (2,731 B)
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

### One undo step per batch, by hand

A windowed Blender on a fresh profile installed with `bmcp install`; one CLI batch of four ops
(a monkey, a torus and a cone, then a red material on all three), then **one Ctrl+Z** pressed
on the keyboard over the 3D view. Object counts come from `bmcp scene` before and after:

```text
bmcp ops  → 0 add: A  1 add: B  2 add: C  3 mat: Red     scene rev 1: 6 objects, A B C with Red
Ctrl+Z    →                                              scene rev 2: 3 objects (Camera, Cube, Light)
```

| After the batch: monkey, torus, cone | After one Ctrl+Z: all three gone |
|---|---|
| ![after the batch](media/undo-1-after-batch.jpg) | ![after one Ctrl+Z](media/undo-2-after-one-ctrl-z.jpg) |

The crate run found two defects, both fixed in B5: `bmcp install` left the extension disabled on a
fresh profile (`install-file --enable` does not save preferences; `doctor` now checks *enabled*),
and `get_object_info` did not take the `object_name` argument older community versions used.

## Quality and security

Each batch was verified by an independent agent that did not see the author's assessment.

| Batch | Function | Code quality | Security | Workspace | Verdict |
|---|---:|---:|---:|---:|---|
| B4 first pass | 6 | 7 | 4 | 9 | block (Ask dialog could hide code) |
| B4 after fixes | 9 | 8 | 8 | 9 | continue |
| Final audit (`f735b10`) | 8 | 8 | 7 | 9 | continue, average 8.1 |
| Re-check (`3f402a7`) | 7 | 7 | 6 | 8 | fix: the glTF check could be bypassed |
| Last check (`f933f69`) | 8 | 8 | 8 | 9 | **continue**, average 8.4; goal items 9.0 |

### Final audit and re-check

Two independent verifiers ran the gate, the Blender tests, `cargo audit`, gitleaks and ruff with
security rules, re-measured every byte figure through `bmcp mcp`, installed bmcp in a temporary
profile (doctor: installed **and enabled**) and attacked the bridge, the py gate, path
confinement and the property setter. Nothing critical or high was found. What they found and
what was done:

| Severity | Finding | Fix |
|---|---|---|
| Medium | A .glTF inside an allowed folder could name a buffer or image outside it, read by the importer before the scrub | every URI is resolved the way Blender's importer does it (embedded only with `data:` **and** `;base64,`; backslashes, percent-encoding, `normpath`) and confined before import; tests for relative, backslash, percent-encoded, absolute, `file:`, `data:` without base64, GLB chunk, and a base64 buffer that must still import |
| Medium | `bmcp headless` needed `--addon` | uses the add-on embedded in bmcp, kept in `<bmcp home>/addon`; the Blender tests run that way |
| Medium | Dead link and empty row in this dossier | this section |
| Low | The py log mirror was saved into .blend files | removed before every save and put back after, in the GUI and headless (headless test fails without it) |
| Low | Look-alike letters were shown as is in the Ask dialog | everything beyond Latin-1 is spelled `\uXXXX` |
| Low | *Run* without the tick did not start the cooldown | every refusal does |
| Low | Session keys rely on folder permissions on Windows | stated in the user guide |
| Low | The install's enable step ran without `--disable-autoexec` | added, asserted by a unit test |
| Low | Each `bmcp headless` left a copy of the add-on in the temp folder | one reused folder per user |
| Low | Confinement code needs Blender 5 data (compositor node groups, `strips_all`, File Output paths) | minimum raised to Blender 5.0 |
| Low | Home folder logic written twice in the extension | one function |
| Low | Docs: CI scope, no-egress scope, `initialize` size; undo screenshot not showing the torus | corrected; first screenshot retaken |

Open lows: some RNA checks are duplicated between `prop` and `mod set`; no tracked ruff
configuration.

### Last check

A third independent verifier, on `f933f69`: gate 9/9, `cargo test -- --ignored` 13 passed
(117 tests inside Blender), `cargo audit` and gitleaks clean. 69 glTF/GLB escape attempts
(`data:` without base64, backslashes, mixed and double percent-encoding, UNC and `\\?\` paths,
drive-relative, over-long names, junctions, alternate data streams, 8.3 names, images by URI and
by buffer view): every one that would open a file is refused before the importer runs; inside
files, base64 data and GLB chunks still import. The py log stays out of saves headless and in
the GUI; nothing is left in the temp folder. No critical, high or medium finding.

| # | Goal item | Score |
|---|---|---:|
| 1 | Loopback HMAC bridge, attacks run nothing | 9 |
| 2 | CVE classes closed | 8 |
| 3 | MCP, 5 tools, 1,336 B + 190 B, `--compat` 2,731 B | 10 |
| 4 | Ops batch for the whole modelling range, one undo step | 9 |
| 5 | Scene reads, factory summary 122 B | 10 |
| 6 | look | 9 |
| 7 | CLI = MCP, `--compat` names | 9 |
| 8 | Reference scenario 2,840 B | 9 |
| 9 | install, doctor, live GUI | 9 |
| 10 | README, guide, dossier | 8 |

Its four lows were fixed in 0.1.1:

| Low (0.1.0) | 0.1.1 |
|---|---|
| An OBJ's `mtllib` could name a material file outside the allowed folders; its colours were read | Blender's OBJ reader never sees the OBJ's own `mtllib` lines: it imports a copy, in bmcp's temp folder (beside the OBJ when its material files are on another drive), that names only the material files bmcp found and checked itself (inside the allowed folders, not hard-linked from elsewhere, no network or device path in their texture lines), written as plain relative paths that Blender and Python resolve alike. Two checks found the first two versions of this fix incomplete, because mirroring Blender's parser left gaps (a control byte, quotes and continuations, then `/` mixed with `\`, which Blender on Windows does not treat as a separator). Tests: ten forms the raw importer reads from outside are never read; a hard-linked .mtl and network textures (two separators in a row or a `?`, quotes and white space ignored) are refused; names and text values holding control characters are refused, so a name cannot become a line of its own in an exported .mtl; inside material files and textures still import; absolute and missing names import without them |
| `<bmcp home>/addon` was on Blender's import path: a module planted beside `bmcp/` ran at `bmcp headless` start, outside the py gate | the package is loaded from its own path; the folder never goes on `sys.path`; no bytecode is written. Staging deletes every file that is not the add-on's and never works through a link: a linked `addon` or `addon/bmcp` is refused, and a link inside is removed. Files are replaced by renaming a new file created under a random name, so a planted hard link is never written through; a folder named like a file is replaced; parallel stagings agree. Unit tests use real junctions and hard links. Folders are 0700 on Unix. A Blender test plants `difflib.py`, `sitecustomize.py` and `bmcp.py`; it fails on 0.1.0 |
| The headless log test depended on the temp path spelling | it saves a copy and reads that |
| No ruff configuration | `ruff.toml` tracked (the install keeps two "enabled" checks on purpose: the enable step checks the exact module it enabled, doctor accepts bmcp from any repository) |

The license texts are in the repository: `LICENSE-MIT`, `LICENSE-APACHE` and `addon/bmcp/LICENSE`
(GPL-3.0, from gnu.org), the last one shipped inside the extension.

Checks of 0.1.1: the first two found the OBJ fix incomplete (fix, 7.5 and 7.5); a third was
stopped by the API's cyber safeguards before its verdict; a narrower review (code, tests and
normal use, no attack files) gave **continue**: Function 8, Code quality 8, Security 8,
Workspace 9, goal items 8.6. Its points (OBJ material files on another drive, `/name.mtl`,
`//` outside texture lines refused, docs) are fixed. One more, pre-dating 0.1.1: a Windows
NT-namespace path (`\??\UNC\host\share`) passed the network check of every path and reached
`realpath()`, which opens it; `?` and `*`, never valid in Windows file names, are now refused first
(test patches `realpath` to fail if it is reached).

Still open: some RNA checks are written twice in `prop` and `mod set`; FBX files and OBJ
textures are not pre-checked (removed after import, see residual risks).

## Residual risks

- A real mouse click on *Run* and *Cancel* in the Ask dialog was tested through Blender's event
  queue, not by a human hand; the 300 s client timeout was tested with a short timeout.
- `py` in *On* mode runs any code with the user's rights: by design, for trusted sessions only.
- The headless stop after 5 s may cut a save or export that is still writing.
- An FBX names its textures inside binary data that bmcp does not pre-read, and an OBJ's checked
  material file may name a texture elsewhere on this computer: Blender opens such a texture while
  importing, before bmcp removes it. Network paths in an OBJ's material files are refused (a check
  for two adjacent separators, quotes and white space ignored); for an FBX that was not tested.
  Prefer glTF for files from untrusted sources.
- A material file with two hard links is refused even when both are inside the allowed folders.
- A texture on a drive letter mapped to a network share looks local: it is not refused.
- On Windows a path with `?` or `*` is refused, so a glTF whose image URI holds `?` (`a.png?v=2`)
  is refused as a whole.
- An OBJ import that is killed leaves its `.bmcp-obj-*` copy behind (beside the OBJ when its
  material files are on another drive); the next OBJ import removes copies over an hour old.
- Tested on Windows 11 with Blender 5.3.1; Blender 5.0-5.2 untested; CI runs the non-Blender
  tests on Linux and Windows; macOS untested.
