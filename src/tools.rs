//! The tool surface shared by the MCP server and the CLI: five tools, hand-written schemas
//! (every byte here is loaded into the model's context at each session).

use crate::bridge::Client;
use crate::compat;
use serde_json::{Value, json};

pub struct Tool {
    pub name: &'static str,
    /// Add-on op that serves the tool.
    pub(crate) op: &'static str,
    pub(crate) description: &'static str,
    pub(crate) schema: &'static str,
    pub(crate) read_only: bool,
    /// The op's arguments from the tool's (`Ok`: the same).
    pub(crate) args: fn(Value) -> Result<Value, String>,
}

pub const INSTRUCTIONS: &str = "Drives the Blender running on this PC. Read with scene, \
change with one ops batch (one undo step), verify with scene fields; look only when a picture \
is needed. help lists op names and args.";

pub const TOOLS: [Tool; 5] = [
    Tool {
        name: "scene",
        op: "scene",
        description: "Read the scene: summary by default.",
        schema: r#"{"type":"object","properties":{"filter":{"type":"string","description":"name glob or type"},"fields":{"type":"string","description":"comma list, see help scene"},"limit":{"type":"integer"},"since":{"type":"integer","description":"only changes after this rev"}}}"#,
        read_only: true,
        args: Ok,
    },
    Tool {
        name: "ops",
        op: "batch",
        description: "Run ops as one undo step: [[op,{args}],…].",
        schema: r#"{"type":"object","properties":{"ops":{"type":"array","items":{"type":"array"}}},"required":["ops"]}"#,
        read_only: false,
        args: Ok,
    },
    Tool {
        name: "look",
        op: "look",
        description: "Picture of the view, saved to a file; inline:true returns a JPEG.",
        schema: r#"{"type":"object","properties":{"camera":{"type":"string"},"max":{"type":"integer"},"inline":{"type":"boolean"}}}"#,
        read_only: true,
        args: Ok,
    },
    Tool {
        name: "py",
        op: "py",
        description: "Run Python (only if enabled in Blender); return data in `result`.",
        schema: r#"{"type":"object","properties":{"code":{"type":"string"}},"required":["code"]}"#,
        read_only: false,
        args: Ok,
    },
    Tool {
        name: "help",
        op: "help",
        description: "List ops, or one op's args.",
        schema: r#"{"type":"object","properties":{"op":{"type":"string"}}}"#,
        read_only: true,
        args: Ok,
    },
];

/// The tools a server offers: the core five, then the `--compat` names when asked.
pub fn profile(compat: bool) -> impl Iterator<Item = &'static Tool> {
    let extra: &'static [Tool] = if compat { &compat::TOOLS } else { &[] };
    TOOLS.iter().chain(extra)
}

pub fn list(compat: bool) -> Value {
    let tools: Vec<Value> = profile(compat)
        .map(|t| {
            let mut v = json!({
                "name": t.name,
                "description": t.description,
                "inputSchema": serde_json::from_str::<Value>(t.schema).expect("valid schema"),
            });
            if t.read_only {
                v["annotations"] = json!({"readOnlyHint": true});
            }
            v
        })
        .collect();
    json!({ "tools": tools })
}

/// What a tool returns: text for both faces, plus an inline image for MCP (`look` with inline).
#[derive(Debug, PartialEq)]
pub struct Output {
    pub text: String,
    /// (base64 data, mime type)
    pub image: Option<(String, String)>,
}

impl From<Value> for Output {
    fn from(v: Value) -> Self {
        let image = match (&v["image"], v["mime"].as_str()) {
            (Value::String(data), Some(mime)) if mime.starts_with("image/") => {
                Some((data.clone(), mime.to_string()))
            }
            _ => None,
        };
        match image {
            Some(_) => Output {
                text: render(v["text"].clone()),
                image,
            },
            None => Output {
                text: render(v),
                image: None,
            },
        }
    }
}

/// Runs a tool (core or compat name) against the default Blender; the text is what both MCP
/// and the CLI print.
pub fn call(name: &str, args: Value) -> Result<Output, String> {
    let tool = profile(true)
        .find(|t| t.name == name)
        .ok_or("unknown tool; tools: scene ops look py help")?;
    let args = match args {
        Value::Null => json!({}),
        Value::Object(_) => args,
        _ => return Err("arguments must be an object".into()),
    };
    let args = (tool.args)(args)?;
    Client::connect_default()
        .and_then(|mut c| c.call(tool.op, args))
        .map(|v| match tool.op {
            "look" => Output::from(v), // only the look op may return an image
            _ => Output {
                text: render(v),
                image: None,
            },
        })
        .map_err(|e| clip(&e, 200))
}

/// At most `max` bytes, cut on a character boundary.
pub(crate) fn clip(s: &str, max: usize) -> String {
    let mut end = s.len().min(max);
    while !s.is_char_boundary(end) {
        end -= 1;
    }
    s[..end].to_string()
}

/// Strings as they are (the add-on already formats them compactly), everything else as
/// minified JSON.
pub fn render(v: Value) -> String {
    match v {
        Value::String(s) => s,
        Value::Null => "ok".into(),
        v => v.to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn schemas_parse_and_list_is_deterministic() {
        assert_eq!(list(false).to_string(), list(false).to_string());
        assert_eq!(list(false)["tools"].as_array().unwrap().len(), 5);
    }

    #[test]
    fn compat_list_extends_the_default_one() {
        let (core, all) = (list(false)["tools"].clone(), list(true)["tools"].clone());
        assert_eq!(all.as_array().unwrap()[..5], core.as_array().unwrap()[..]);
        assert_eq!(all.as_array().unwrap().len(), 5 + compat::TOOLS.len());
    }

    #[test]
    fn compat_args_are_checked_before_any_connection() {
        let e = call("get_object_info", json!({"name": 3})).unwrap_err();
        assert!(e.starts_with("name must be"), "{e}");
        let e = call("get_object_info", Value::Null).unwrap_err();
        assert!(e.starts_with("name must be"), "{e}");
    }

    #[test]
    fn inline_images_split_from_text() {
        let out =
            Output::from(json!({"text": "p.jpg 64x36", "image": "/9j/", "mime": "image/jpeg"}));
        assert_eq!(out.text, "p.jpg 64x36");
        assert_eq!(out.image, Some(("/9j/".into(), "image/jpeg".into())));
        let out = Output::from(json!({"image": "x", "mime": "text/html"}));
        assert!(out.image.is_none());
        assert_eq!(Output::from(json!("rows")).text, "rows");
    }

    #[test]
    fn clip_keeps_utf8_whole() {
        assert_eq!(clip("é", 1), "");
        assert_eq!(clip("abc", 200), "abc");
    }

    #[test]
    fn unknown_tool_is_one_line() {
        let e = call("nope", Value::Null).unwrap_err();
        assert!(e.starts_with("unknown tool") && !e.contains('\n'));
    }
}
