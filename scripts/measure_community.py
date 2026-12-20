# SPDX-License-Identifier: MIT OR Apache-2.0
"""Bytes the community Blender MCP server puts in the model's context, measured from its source.

    python -I scripts/measure_community.py <checkout of github.com/ahujasid/blender-mcp>

Reads `src/blender_mcp/server.py` with `ast` only: nothing of it is imported, installed or run.
Rebuilds the `tools/list` reply the way the official MCP Python SDK 1.29 (the version that
project locks) builds it: description = the raw docstring, inputSchema = the pydantic schema of
the parameters (`ctx` left out), outputSchema = `{"result": ...}` for `-> str`, none for
`CallToolResult` or no annotation; title, annotations, icons and `_meta` as declared. Tools marked
`visibility: ["app"]` are left out, as that server does for clients without MCP Apps (Claude
Code). Prints the bytes of the compact JSON-RPC reply, of each tool, and of the instructions.
"""

import ast
import json
import sys
from pathlib import Path
from urllib.parse import quote

SCALARS = {"str": "string", "int": "integer", "float": "number", "bool": "boolean"}


def schema(t):
    """pydantic 2 JSON schema of a simple annotation (what these tools use)."""
    if isinstance(t, ast.BinOp):  # a | b
        parts = []
        for side in (t.left, t.right):
            s = schema(side)
            parts += s.get("anyOf", [s])
        return {"anyOf": parts}
    if isinstance(t, ast.Constant) and t.value is None:
        return {"type": "null"}
    if isinstance(t, ast.Name):
        if t.id == "dict":
            return {"additionalProperties": True, "type": "object"}
        if t.id == "list":
            return {"items": {}, "type": "array"}
        return {"type": SCALARS[t.id]}
    if isinstance(t, ast.Subscript) and ast.unparse(t.value) == "list":
        return {"items": schema(t.slice), "type": "array"}
    raise ValueError(f"unsupported annotation {ast.unparse(t)}")


def title(name):
    return " ".join(w.capitalize() for w in name.split("_"))


def input_schema(fn):
    a = fn.args
    defaults = [None] * (len(a.args) - len(a.defaults)) + list(a.defaults)
    props, required = {}, []
    for arg, default in zip(a.args, defaults):
        if arg.annotation is not None and ast.unparse(arg.annotation) == "Context":
            continue
        p = schema(arg.annotation)
        if default is None:
            required.append(arg.arg)
        else:
            p["default"] = ast.literal_eval(default)
        p["title"] = title(arg.arg)
        props[arg.arg] = p
    s = {"properties": props}
    if required:
        s["required"] = required
    s.update(title=f"{fn.name}Arguments", type="object")
    return s


def output_schema(fn):
    if fn.returns is None or ast.unparse(fn.returns) != "str":
        return None  # CallToolResult or no annotation: no output schema
    return {
        "properties": {"result": {"title": "Result", "type": "string"}},
        "required": ["result"],
        "title": f"{fn.name}Output",
        "type": "object",
    }


def constants(tree, extra):
    """Module-level literal constants, plus the ones defined in sibling modules."""
    env = dict(extra)
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            try:
                env[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    return env


def decorator_kwargs(deco, env):
    out = {}
    for kw in getattr(deco, "keywords", []):
        v = kw.value
        src = ast.unparse(v)
        if src == "_READ_ONLY":
            out[kw.arg] = {"readOnlyHint": True}
        elif src == "[viewport_icon()]":
            out[kw.arg] = [
                {
                    "src": "data:image/svg+xml," + quote(env["_VIEWPORT_ICON_SVG"]),
                    "mimeType": "image/svg+xml",
                    "sizes": ["any"],
                }
            ]
        else:
            out[kw.arg] = value(v, env)
    return out


def value(node, env):
    """A decorator argument built from literals and known constants; anything else is refused
    (nothing of the measured source is evaluated)."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name) and node.id in env:
        return env[node.id]
    if isinstance(node, ast.List):
        return [value(e, env) for e in node.elts]
    if isinstance(node, ast.Dict):
        out = {}
        for k, v in zip(node.keys, node.values):
            if k is None:  # {**OTHER}
                out.update(value(v, env))
            else:
                out[value(k, env)] = value(v, env)
        return out
    raise ValueError(f"cannot measure decorator argument {ast.unparse(node)}")


def tools(server, env):
    for fn in server.body:
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        deco = next(
            (d for d in fn.decorator_list if "mcp.tool" in ast.unparse(d)), None
        )
        if deco is None:
            continue
        kw = decorator_kwargs(deco, env)
        tool = {"name": fn.name}
        if "title" in kw:
            tool["title"] = kw["title"]
        tool["description"] = ast.get_docstring(fn, clean=False) or ""
        tool["inputSchema"] = input_schema(fn)
        if (out := output_schema(fn)) is not None:
            tool["outputSchema"] = out
        for key, wire in (
            ("icons", "icons"),
            ("annotations", "annotations"),
            ("meta", "_meta"),
        ):
            if key in kw:
                tool[wire] = kw[key]
        yield tool


def main(root):
    pkg = Path(root) / "src" / "blender_mcp"
    apps = ast.parse((pkg / "openai_apps.py").read_text(encoding="utf-8"))
    server = ast.parse((pkg / "server.py").read_text(encoding="utf-8"))
    env = constants(server, constants(apps, {}))
    every = list(tools(server, env))
    visible = [
        t
        for t in every
        if (t.get("_meta") or {}).get("ui", {}).get("visibility") != ["app"]
    ]
    dump = lambda v: json.dumps(v, ensure_ascii=False, separators=(",", ":")).encode()
    reply = lambda ts: len(dump({"jsonrpc": "2.0", "id": 1, "result": {"tools": ts}}))
    print(f"tools/list reply, Claude Code ({len(visible)} tools): {reply(visible)} B")
    print(f"tools/list reply, MCP Apps clients ({len(every)} tools): {reply(every)} B")
    print(f"instructions: {len(env['SERVER_INSTRUCTIONS'].encode())} B")
    print(
        "descriptions alone:", sum(len(t["description"].encode()) for t in visible), "B"
    )
    for t in sorted(visible, key=lambda t: -len(dump(t))):
        print(f"  {t['name']}: {len(dump(t))} B")


if __name__ == "__main__":
    main(sys.argv[1])
