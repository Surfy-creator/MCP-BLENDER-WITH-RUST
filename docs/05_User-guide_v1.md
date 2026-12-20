# bmcp user guide

For people who model in Blender with Claude Code (or another MCP client) through bmcp.

## 1. Set up once

1. Build or get `bmcp` (`cargo build --release` gives `target/release/bmcp`). Put it in a stable
   folder, for example `%LOCALAPPDATA%\Programs\bmcp\` on Windows.
2. `bmcp install` — finds Blender (the `--blender <exe>` flag, `BLENDER_EXE`, `PATH`, then the
   usual install folders, Steam included), validates, builds, installs and enables the
   extension, saves Blender's preferences, and prints the line for step 3.
3. `claude mcp add -s user bmcp -- "<path to bmcp>" mcp`
4. Start Blender, then `bmcp doctor`. Every line should say `ok`:

   ```text
   ok   Blender 5.3.1 (install folder): …\blender.exe
   ok   extension bmcp installed and enabled
   ok   sessions: 1 file(s), 1 live, 0 stale removed: …\bmcp\sessions
   ok   ping pid 784: Blender 5.3.1
   ok   Claude Code: bmcp registered (user scope)
   ```

   A `FAIL` line says what to do. Common ones: no live session (Blender is not open, or the
   extension is disabled in *Preferences › Add-ons*); Claude Code not registered (step 3).

After updating bmcp, run `bmcp install` again and restart Blender.

## 2. Work with Claude

Ask in plain words ("model a wooden crate with iron bands, render it"). Claude uses five tools:

- `scene` to read what is there. A summary costs about 120 bytes; it asks for more fields
  (`dims`, `mats`, `mods`, `tris`…) only when needed, and `since` returns only what changed.
- `ops` to change the scene: one call carries a whole batch, and the batch is **one undo step**
  in Blender (Ctrl+Z takes the whole batch back).
- `help` to learn an op's arguments when it needs them.
- `look` to see the result. The picture goes to a file in bmcp's temp folder; Claude gets it
  inline only when it asks.
- `py` for anything the ops do not cover — only if you allowed it (section 3).

Example batch (CLI or MCP):

```json
{"ops": [
  ["add", {"type": "cube", "name": "Crate", "size": 1}],
  ["mod", {"on": "Crate", "type": "BEVEL", "set": {"width": 0.02}}],
  ["mat", {"name": "Wood", "color": [0.42, 0.26, 0.12], "rough": 0.8, "on": "Crate"}],
  ["tex", {"mat": "Wood", "path": "wood.png"}],
  ["render", {"path": "crate.png", "res": [640, 360]}]
]}
```

If one op fails, the batch stops there and the reply names the op and the reason; ops before it
are kept (and undone together with Ctrl+Z).

## 3. Python, and when to allow it

`py` is off by default. Change it in *Edit › Preferences › Add-ons › bmcp › Python*. No
request can change it.

| Mode | What happens | Use it when |
|---|---|---|
| Off | Every `py` call is refused, and logged | Default; ops cover most modelling |
| Ask | A dialog shows each call's code; nothing runs until you tick *I have read all of it* and click *Run* | You want Claude's scripts but to see each one |
| On | Every call runs with your rights | A trusted session where you watch the work |

In the Ask dialog:

- Long lines are wrapped (`↪` marks a continuation); invisible characters and any character
  beyond Latin-1 (look-alikes such as Cyrillic letters) are shown as `\uXXXX`, with a note when the code is not shown exactly as typed. The full code is
  also in the Text Editor block `bmcp-py-pending` while the dialog is open.
- Enter, Cancel or *Run* without the tick refuses. After a refusal, new `py` requests are refused for 10 seconds.
- If Claude stopped waiting (5 minutes) or disconnected, a late *Run* runs nothing.
- Opening another file cancels the pending call.

Every call — run, refused or cancelled — is written to `py-log.txt` in bmcp's folder before
anything runs, with its time, mode, size, hash and first line. The panel shows the last line.
When the log cannot be written, nothing runs.

## 4. Files

Relative paths land in the work folder (`<bmcp home>/work`; set `BMCP_WORK` to choose another).
Allowed: that folder, bmcp's temp folder and the folder of the open .blend. Anything else —
other folders, `..`, network or device paths, links that lead out — is refused. A glTF whose
buffers or images point outside those folders is refused. An OBJ is imported with only the
material files (`mtllib`, and the .mtl named like the OBJ) that bmcp finds inside those folders:
one outside them, one with several hard links, or one whose texture lines name a network or
device path is refused; a name that leads nowhere is skipped. Textures elsewhere on this computer
that a material file names, and an FBX's textures, are loaded by Blender and then removed: prefer
glTF from untrusted sources. Names and text values given to ops cannot hold control characters
(a newline, a tab).

bmcp home: `%LOCALAPPDATA%\bmcp` on Windows, `~/.local/state/bmcp` elsewhere, or `BMCP_HOME`.
It holds the session keys: keep it in a folder only you can read (on Windows bmcp relies on
the folder's permissions; never point `BMCP_HOME` at a shared folder). bmcp refuses to stage its add-on into
`<bmcp home>/addon` when that folder, or `addon/bmcp`, is a link.

## 5. Skills written for the community MCP

Register `bmcp mcp --compat` instead of `bmcp mcp` to add `execute_blender_code`,
`get_scene_info`, `get_objects_summary`, `get_object_info`, `get_viewport_screenshot`,
`render_viewport_to_path` and `render_thumbnail_to_path`. `execute_blender_code` follows the
Python mode above.

## 6. Without a window

`bmcp headless [--blender <exe>] [--py on|off] [file.blend]` starts a background Blender serving
bmcp, with the add-on embedded in bmcp (`--addon <folder>` to use another copy), and stops it when bmcp ends (within 5 seconds, even in the middle of a call). `look` then renders
with Workbench.

## 7. Known limits

- Undo is per batch in the GUI; a background Blender has no undo.
- Linked libraries of a .blend inside the allowed folders may still point to their own files.
- The width of the Ask dialog's lines is measured with Blender's default font at the current UI
  scale; a custom interface font may wrap differently (the full code stays in the text block).
- Needs Blender 5.0 or later. Tested on Windows 11 with Blender 5.3.1; CI runs the non-Blender tests on Linux and Windows.
