# bmcp vs the community Blender MCP: context cost and speed

Measured on 2026-12-20. Community server: `ahujasid/blender-mcp` (package `mcp-for-blender`)
**2.6.7**, commit `4cae3ff`, built on the official MCP Python SDK 1.29.0 that it locks. bmcp:
0.1.0. Bytes are UTF-8 bytes of the compact JSON the server sends; tokens are estimated as
bytes ÷ 4 (the real count depends on the model's tokenizer).

## What every conversation pays up front

An MCP client puts the server's tool definitions and instructions into the model's context for
the whole conversation, on every request.

| Sent to the model | Community 2.6.7 | bmcp | Ratio |
|---|---:|---:|---:|
| `tools/list` reply, Claude Code (no MCP Apps) | 30,981 B (13 tools) | 1,336 B (5 tools) | 23× smaller |
| `tools/list` reply, MCP Apps clients | 33,672 B (18 tools) | 1,336 B | 25× smaller |
| Server instructions | 1,908 B | 190 B | 10× smaller |
| **Total per conversation (Claude Code)** | **32,889 B ≈ 8,200 tokens** | **1,526 B ≈ 380 tokens** | **21.6× smaller** |
| bmcp `--compat` (adds the 7 community names) | — | 2,731 B | 11× smaller |

Largest community definitions: `render_cloud` 4,550 B, `generate_video` 3,799 B, `look` 3,183 B,
`generate_3d` 2,990 B, `generate_gaussian_world` 2,651 B, `generate_image` 2,641 B,
`search_assets` 2,469 B, `get_scene_info` 2,063 B, `import_asset` 2,001 B,
`get_addon_status` 1,542 B, `record_trajectory_feedback` 1,319 B, `execute_blender_code` 1,004 B,
`disable_telemetry` 711 B.

bmcp: `scene` 380 B, `look` 260 B, `ops` 193 B, `py` 187 B, `help` 165 B. The detail of each op
(`add`, `mat`, `xf`, …) is not in the definitions: the model asks `help` for the one op it needs,
when it needs it.

### Like for like

Part of the gap is scope: the community server also offers asset stores, AI generation, cloud
rendering and telemetry; bmcp has none of these by design (no network code at all). Comparing
only the tools both have:

| Job | Community | bmcp |
|---|---:|---:|
| Read the scene | `get_scene_info` 2,063 B | `scene` 380 B |
| Run Python | `execute_blender_code` 1,004 B | `py` 187 B |
| See the viewport | `look` 3,183 B | `look` 260 B |
| **Sum** | **6,250 B** | **827 B (7.6× smaller)** |
| Edit without Python | — (Python only) | `ops` 193 B + `help` 165 B |

### Images

The community `look` returns the picture inline, 768 px on the long side by default, and its
instructions say images stay in the conversation. At Anthropic's published rate
(width × height ÷ 750 tokens) a 768 × 432 capture costs about 440 tokens each time. bmcp `look`
writes the picture to a file and answers with its path (a few dozen bytes); the image enters the
context only with `inline: true`, and `max` caps its size.

### Note on deferred tools

Clients that defer large tool sets (Claude Code's tool search, for example) load only tool names
first and a definition when the model reaches for it. The up-front gap then shrinks, but each
tool still costs its full definition when loaded: 3,183 B for the community `look` against 260 B
for bmcp's.

## Speed (bmcp)

Release build, Windows 11, Blender 5.3.1 headless, 20 and 100 runs:

| Measure | bmcp |
|---|---:|
| Binary | 648 KiB, no runtime to install |
| Cold start: launch `bmcp mcp`, `initialize`, `tools/list`, exit | 6.2 ms median |
| `scene` call round trip, each with a new loopback connection and mutual HMAC handshake | 1.8 ms |
| `scene` answer for Blender's default scene | 122 B of text |

The community server was **not run**: this project never installs or runs it (its earlier
releases exposed unauthenticated code execution). Its speed is therefore not compared here; only
its definitions, read from its source, are.

## How to reproduce

- bmcp: `bmcp mcp` reads JSON-RPC lines on stdin; send `initialize` and `tools/list` and count the
  bytes of each reply line. The integration tests print the same sizes
  (`cargo test -- --ignored`, with `BLENDER_EXE` set).
- Community: `python -I scripts/measure_community.py <checkout of ahujasid/blender-mcp>`. The
  script reads `server.py` with Python's `ast` module only (nothing of it is imported or run) and
  rebuilds the `tools/list` reply the way the MCP Python SDK 1.29 builds it: the raw docstring as
  description, the pydantic schema of the parameters, an output schema for `-> str` tools,
  titles, annotations, icons and `_meta` as declared, app-only tools left out for clients without
  MCP Apps.
