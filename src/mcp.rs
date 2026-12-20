//! MCP over stdio, dual-era: modern 2026-07-28 (stateless, `server/discover`, version in
//! each request's `_meta`) and legacy `initialize` clients. Newline-delimited JSON-RPC.

use crate::tools::{self, Output};
use serde_json::{Value, json};
use std::io::{self, BufRead, Write};

const MODERN: &str = "2026-07-28";
const LEGACY: [&str; 4] = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"];
const META_VERSION: &str = "io.modelcontextprotocol/protocolVersion";
const META_CAPS: &str = "io.modelcontextprotocol/clientCapabilities";
/// A JSON-RPC line longer than this is refused (tool arguments are small).
const MAX_LINE: usize = 4 << 20;

/// Serves until stdin closes; `compat` adds the community tool names (see `compat`).
pub fn serve(compat: bool) -> io::Result<()> {
    let trace = std::env::var_os("BMCP_TRACE").is_some();
    let mut stdin = io::stdin().lock();
    let mut out = io::stdout().lock();
    while let Some(line) = next_line(&mut stdin, MAX_LINE)? {
        let reply = match line {
            None => Some(error(Value::Null, -32600, "request too large")),
            Some(bytes) => match serde_json::from_slice::<Value>(&bytes) {
                Ok(msg) => {
                    if trace {
                        eprintln!("bmcp: <- {}", msg["method"]);
                    }
                    handle(&msg, compat, tools::call)
                }
                Err(_) if bytes.trim_ascii().is_empty() => None,
                Err(_) => Some(error(Value::Null, -32700, "parse error")),
            },
        };
        if let Some(r) = reply {
            writeln!(out, "{r}")?;
            out.flush()?;
        }
    }
    Ok(())
}

/// The next line without its newline, never holding more than `max` bytes: `Some(None)` for a
/// line that was longer (it is skipped up to its end), `None` at end of input.
fn next_line(r: &mut impl BufRead, max: usize) -> io::Result<Option<Option<Vec<u8>>>> {
    let mut line = Vec::new();
    let mut too_long = false;
    loop {
        let buf = r.fill_buf()?;
        if buf.is_empty() {
            return Ok((too_long || !line.is_empty()).then(|| (!too_long).then_some(line)));
        }
        let (chunk, done) = match buf.iter().position(|&b| b == b'\n') {
            Some(i) => (&buf[..i], i + 1),
            None => (buf, buf.len()),
        };
        let end = chunk.len() < done;
        if !too_long && line.len() + chunk.len() <= max {
            line.extend_from_slice(chunk);
        } else {
            too_long = true;
            line = Vec::new();
        }
        r.consume(done);
        if end {
            return Ok(Some((!too_long).then_some(line)));
        }
    }
}

/// One message in, at most one reply out (notifications and client responses get none).
/// `compat` selects the tool profile; `call` runs a tool.
pub fn handle(
    msg: &Value,
    compat: bool,
    call: impl Fn(&str, Value) -> Result<Output, String>,
) -> Option<Value> {
    let Some(obj) = msg.as_object() else {
        return Some(error(Value::Null, -32600, "invalid request"));
    };
    let Some(method) = obj.get("method").and_then(Value::as_str) else {
        if obj.contains_key("result") || obj.contains_key("error") {
            return None; // a response from the client: this server sends no requests
        }
        return Some(error(Value::Null, -32600, "invalid request"));
    };
    let id = obj.get("id")?.clone(); // no id: a notification
    if !(id.is_string() || id.is_i64() || id.is_u64()) {
        return Some(error(
            Value::Null,
            -32600,
            "id must be a string or an integer",
        ));
    }
    let params = &msg["params"];
    let meta = &params["_meta"];
    if !meta[META_VERSION].is_null() || !meta[META_CAPS].is_null() {
        match meta[META_VERSION].as_str() {
            Some(MODERN) => {}
            Some(v) => {
                return Some(json!({"jsonrpc": "2.0", "id": id, "error": {
                    "code": -32022, "message": "Unsupported protocol version",
                    "data": {"supported": [MODERN], "requested": tools::clip(v, 32)}}}));
            }
            None => return Some(error(id, -32602, "_meta needs a protocolVersion string")),
        }
        if !meta[META_CAPS].is_object() {
            return Some(error(id, -32602, "missing clientCapabilities in _meta"));
        }
    }
    let result = match method {
        "server/discover" => discover(),
        "initialize" => initialize(params["protocolVersion"].as_str()),
        "ping" => json!({}),
        "tools/list" => tools::list(compat),
        "tools/call" => {
            let name = params["name"].as_str().unwrap_or("");
            if !tools::profile(compat).any(|t| t.name == name) {
                return Some(error(
                    id,
                    -32602,
                    "unknown tool; tools: scene ops look py help",
                ));
            }
            tool_result(call(name, params["arguments"].clone()))
        }
        _ => return Some(error(id, -32601, "method not found")),
    };
    Some(json!({"jsonrpc": "2.0", "id": id, "result": complete(result)}))
}

fn discover() -> Value {
    json!({
        "supportedVersions": [MODERN],
        "capabilities": {"tools": {}},
        "instructions": tools::INSTRUCTIONS,
        "ttlMs": 3_600_000,
        "cacheScope": "public",
    })
}

fn initialize(requested: Option<&str>) -> Value {
    let version = requested
        .filter(|v| LEGACY.contains(v))
        .unwrap_or(LEGACY[0]);
    json!({
        "protocolVersion": version,
        "capabilities": {"tools": {}},
        "serverInfo": server_info(),
        "instructions": tools::INSTRUCTIONS,
    })
}

fn tool_result(r: Result<Output, String>) -> Value {
    match r {
        Ok(out) => {
            let mut content = vec![json!({"type": "text", "text": out.text})];
            if let Some((data, mime)) = out.image {
                content.push(json!({"type": "image", "data": data, "mimeType": mime}));
            }
            json!({ "content": content })
        }
        Err(e) => json!({"content": [{"type": "text", "text": e}], "isError": true}),
    }
}

/// Modern results carry `resultType` and the server's identity; legacy clients ignore both.
fn complete(mut result: Value) -> Value {
    result["resultType"] = json!("complete");
    result["_meta"] = json!({"io.modelcontextprotocol/serverInfo": server_info()});
    result
}

fn server_info() -> Value {
    json!({"name": "bmcp", "version": env!("CARGO_PKG_VERSION")})
}

fn error(id: Value, code: i64, message: &str) -> Value {
    json!({"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}})
}

#[cfg(test)]
mod tests {
    use super::*;

    fn no_blender(_: &str, _: Value) -> Result<Output, String> {
        Err("no Blender".into())
    }

    fn modern(method: &str, params: Value) -> Value {
        let mut p = params;
        p["_meta"] = json!({META_VERSION: MODERN, META_CAPS: {}});
        handle(
            &json!({"jsonrpc":"2.0","id":1,"method":method,"params":p}),
            false,
            no_blender,
        )
        .unwrap()
    }

    #[test]
    fn discover_lists_modern_version() {
        let r = modern("server/discover", json!({}));
        assert_eq!(r["result"]["supportedVersions"], json!([MODERN]));
        assert_eq!(r["result"]["resultType"], "complete");
    }

    #[test]
    fn unsupported_version_lists_supported() {
        let msg = json!({"jsonrpc":"2.0","id":2,"method":"tools/list",
            "params":{"_meta":{META_VERSION:"1900-01-01", META_CAPS:{}}}});
        let r = handle(&msg, false, no_blender).unwrap();
        assert_eq!(r["error"]["code"], -32022);
        assert_eq!(r["error"]["data"]["supported"], json!([MODERN]));
    }

    #[test]
    fn modern_request_without_capabilities_is_invalid() {
        let msg = json!({"jsonrpc":"2.0","id":3,"method":"tools/list",
            "params":{"_meta":{META_VERSION: MODERN}}});
        assert_eq!(
            handle(&msg, false, no_blender).unwrap()["error"]["code"],
            -32602
        );
    }

    #[test]
    fn legacy_initialize_negotiates() {
        let msg = json!({"jsonrpc":"2.0","id":0,"method":"initialize",
            "params":{"protocolVersion":"2025-06-18","capabilities":{}}});
        let r = handle(&msg, false, no_blender).unwrap();
        assert_eq!(r["result"]["protocolVersion"], "2025-06-18");
        let msg = json!({"jsonrpc":"2.0","id":0,"method":"initialize",
            "params":{"protocolVersion":"2099-01-01"}});
        assert_eq!(
            handle(&msg, false, no_blender).unwrap()["result"]["protocolVersion"],
            LEGACY[0]
        );
    }

    #[test]
    fn notifications_get_no_reply_and_unknown_methods_an_error() {
        let n = json!({"jsonrpc":"2.0","method":"notifications/initialized"});
        assert!(handle(&n, false, no_blender).is_none());
        assert_eq!(modern("nope", json!({}))["error"]["code"], -32601);
    }

    #[test]
    fn malformed_messages_get_invalid_request() {
        for m in [
            json!([]),
            json!(5),
            json!(null),
            json!({"id": 1}),
            json!({"id": 1.5, "method": "ping"}),
            json!({"id": [1], "method": "ping"}),
        ] {
            assert_eq!(
                handle(&m, false, no_blender).unwrap()["error"]["code"],
                -32600,
                "{m}"
            );
        }
        let response = json!({"jsonrpc":"2.0","id":7,"result":{}});
        assert!(handle(&response, false, no_blender).is_none());
    }

    #[test]
    fn modern_meta_is_checked_and_echoes_are_bounded() {
        let long = "9".repeat(5000);
        let msg = json!({"jsonrpc":"2.0","id":2,"method":"ping","params":{"_meta":{META_VERSION: long, META_CAPS:{}}}});
        assert!(handle(&msg, false, no_blender).unwrap().to_string().len() < 300);
        let msg = json!({"jsonrpc":"2.0","id":2,"method":"ping","params":{"_meta":{META_VERSION: 5, META_CAPS:{}}}});
        assert_eq!(
            handle(&msg, false, no_blender).unwrap()["error"]["code"],
            -32602
        );
        let msg = json!({"jsonrpc":"2.0","id":2,"method":"ping","params":{"_meta":{META_CAPS:{}}}});
        assert_eq!(
            handle(&msg, false, no_blender).unwrap()["error"]["code"],
            -32602
        );
        let r = modern("tools/call", json!({"name": "x".repeat(3000)}));
        assert_eq!(r["error"]["code"], -32602);
        assert!(r.to_string().len() < 200);
    }

    #[test]
    fn lines_are_bounded_and_bytes_kept_raw() {
        let mut input = io::Cursor::new(b"ab\ncdefgh\n\xff\nlast".to_vec());
        assert_eq!(
            next_line(&mut input, 4).unwrap(),
            Some(Some(b"ab".to_vec()))
        );
        assert_eq!(next_line(&mut input, 4).unwrap(), Some(None));
        assert_eq!(next_line(&mut input, 4).unwrap(), Some(Some(vec![0xff])));
        assert_eq!(
            next_line(&mut input, 4).unwrap(),
            Some(Some(b"last".to_vec()))
        );
        assert_eq!(next_line(&mut input, 4).unwrap(), None);
    }

    #[test]
    fn tool_errors_are_results_with_is_error() {
        let r = modern("tools/call", json!({"name":"scene","arguments":{}}));
        assert_eq!(r["result"]["isError"], true);
        assert_eq!(r["result"]["content"][0]["text"], "no Blender");
    }

    /// T1/T2 budgets (docs/02): what every session pays before its first call.
    #[test]
    fn context_budgets() {
        // The whole JSON-RPC reply line, as the client receives it.
        let list = modern("tools/list", json!({})).to_string();
        eprintln!(
            "tools/list reply: {} bytes · instructions: {} bytes",
            list.len(),
            tools::INSTRUCTIONS.len()
        );
        assert!(list.len() <= 2000, "tools/list {} bytes", list.len());
        assert!(tools::INSTRUCTIONS.len() <= 400);
    }

    /// The `--compat` profile: its tools/list reply line, and its names only there.
    #[test]
    fn compat_profile_budget_and_names() {
        let req = |method: &str, params: Value| json!({"jsonrpc":"2.0","id":1,"method":method,"params":params});
        let list = handle(&req("tools/list", json!({})), true, no_blender)
            .unwrap()
            .to_string();
        eprintln!("tools/list --compat reply: {} bytes", list.len());
        assert!(
            list.len() <= 4000,
            "tools/list --compat {} bytes",
            list.len()
        );
        let call = req("tools/call", json!({"name": "get_scene_info"}));
        assert_eq!(
            handle(&call, false, no_blender).unwrap()["error"]["code"],
            -32602
        );
        let r = handle(&call, true, no_blender).unwrap();
        assert_eq!(r["result"]["content"][0]["text"], "no Blender");
    }
}
