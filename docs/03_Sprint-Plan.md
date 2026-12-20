# 03 — Sprint plan (batches)

Every batch: branch from `main`, gate §9 (fmt, clippy -D warnings, tests, cargo audit, secret scan,
security check), independent verifier from size M, `/ship` by the user.

| Batch | Content | Criteria | Size | Sensitive |
|---|---|---|---|---|
| B1 Bridge | Rust crate skeleton; framing + mutual HMAC handshake (Rust + Python); add-on skeleton (listener thread, bounded queue, timer drain in GUI, blocking loop headless); session file; `ping`; `bmcp headless`; integration test against Blender 5.3.1 | S1 S2 S3 F7 | M–L | **yes** (auth) → full audit |
| B2 MCP + CLI | stdio JSON-RPC (`initialize`, `server/discover`, `tools/list`, `tools/call`); 5 tools with hand-written schemas; CLI; byte-measurement harness (`mcp::tests::context_budgets`, Blender test reply sizes) | F5 F6 F9 T1 T2 T5 | M | no |
| B3 Ops | compact text encoder for scene reads; scene read + revision/delta; object, transform, material, modifier, collection, camera/light ops; one undo step per batch; path confinement; save/open/import/export; render + `look` | F1 F2 F3 S5 T3 T4 | L | yes (file paths) |
| B4 Exec, compat, install | gated `py` (off/ask/on, audit log, panel); `--compat` profile; `bmcp install` / `doctor`; extension manifest | F4 F8 S4 S6 | M | **yes** (code exec) → full audit |
| B5 Proof & release | token scenario vs community baseline (cold session, `help` calls included, default and `--compat`); live GUI run; README/user guide; final full audit + quality review; dossier; tag | T4 all | M | — |

P0: B1–B4. B5 closes the project. Stretch (later): asset libraries without network (local folders), geometry-nodes ops, animation keyframes ops.
