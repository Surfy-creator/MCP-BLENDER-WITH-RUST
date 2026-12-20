//! `bmcp mcp --compat`: the tool names of the community and Blender Lab servers, for skills
//! that call them, each mapped onto a bmcp op (docs/02, compat profile).

use crate::tools::Tool;
use serde_json::{Value, json};

const NO_ARGS: &str = r#"{"type":"object","properties":{}}"#;
const PATH_ARG: &str =
    r#"{"type":"object","properties":{"path":{"type":"string"}},"required":["path"]}"#;

pub const TOOLS: [Tool; 7] = [
    Tool {
        name: "execute_blender_code",
        op: "py",
        description: "Run Python in Blender (only if enabled there); return data in `result`.",
        schema: r#"{"type":"object","properties":{"code":{"type":"string"}},"required":["code"]}"#,
        read_only: false,
        args: Ok,
    },
    Tool {
        name: "get_scene_info",
        op: "scene",
        description: "Scene summary: one row per object.",
        schema: NO_ARGS,
        read_only: true,
        args: scene_info,
    },
    Tool {
        name: "get_objects_summary",
        op: "scene",
        description: "Objects with type, location and dimensions.",
        schema: NO_ARGS,
        read_only: true,
        args: objects_summary,
    },
    Tool {
        name: "get_object_info",
        op: "scene",
        description: "One object: transform, size, materials, modifiers, counts.",
        schema: r#"{"type":"object","properties":{"name":{"type":"string"}},"required":["name"]}"#,
        read_only: true,
        args: object_info,
    },
    Tool {
        name: "get_viewport_screenshot",
        op: "look",
        description: "JPEG of the view; max_size: longest side in px.",
        schema: r#"{"type":"object","properties":{"max_size":{"type":"integer"}}}"#,
        read_only: true,
        args: screenshot,
    },
    Tool {
        name: "render_viewport_to_path",
        op: "batch",
        description: "Render a still to path (.png/.jpg in the allowed folders).",
        schema: PATH_ARG,
        read_only: false,
        args: render_to_path,
    },
    Tool {
        name: "render_thumbnail_to_path",
        op: "batch",
        description: "Render a still to path (.png/.jpg in the allowed folders).",
        schema: PATH_ARG,
        read_only: false,
        args: render_to_path,
    },
];

fn scene_info(_: Value) -> Result<Value, String> {
    Ok(json!({}))
}

fn objects_summary(_: Value) -> Result<Value, String> {
    Ok(json!({"fields": "type,loc,dims"}))
}

fn object_info(args: Value) -> Result<Value, String> {
    let name = (args["name"].as_str())
        .or(args["object_name"].as_str()) // the name older community versions used
        .filter(|n| !n.is_empty())
        .ok_or("name must be a non-empty string")?;
    Ok(json!({"filter": exact_name(name),
        "fields": "type,loc,rot,scale,dims,mats,mods,verts,tris"}))
}

fn screenshot(args: Value) -> Result<Value, String> {
    let mut look = json!({"inline": true});
    if let Some(max) = args.get("max_size") {
        look["max"] = max.clone();
    }
    Ok(look)
}

fn render_to_path(args: Value) -> Result<Value, String> {
    let path = args["path"].as_str().ok_or("path must be a string")?;
    Ok(json!({"ops": [["render", {"path": path}]]}))
}

/// A `scene` filter matching only the object named `name`: the filter is a name glob unless it
/// spells an object type (`Camera`, `Light`), so glob characters and a leading letter go in
/// brackets (`[C]amera`).
fn exact_name(name: &str) -> String {
    name.chars()
        .enumerate()
        .map(|(i, c)| match c {
            '*' | '?' | '[' => format!("[{c}]"),
            c if i == 0 && c.is_alphanumeric() => format!("[{c}]"),
            c => c.to_string(),
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mapped(name: &str, args: Value) -> (&'static str, Result<Value, String>) {
        let t = TOOLS.iter().find(|t| t.name == name).unwrap();
        (t.op, (t.args)(args))
    }

    #[test]
    fn names_map_onto_ops() {
        let (op, a) = mapped("get_objects_summary", json!({"x": 1}));
        assert_eq!(
            (op, a.unwrap()),
            ("scene", json!({"fields": "type,loc,dims"}))
        );
        let (op, a) = mapped("execute_blender_code", json!({"code": "result=1"}));
        assert_eq!((op, a.unwrap()), ("py", json!({"code": "result=1"})));
        let (op, a) = mapped("render_thumbnail_to_path", json!({"path": "t.png"}));
        assert_eq!(
            (op, a.unwrap()),
            ("batch", json!({"ops": [["render", {"path": "t.png"}]]}))
        );
        assert!(mapped("render_viewport_to_path", json!({})).1.is_err());
    }

    #[test]
    fn screenshot_is_inline_and_sends_max_only_when_given() {
        let (op, a) = mapped("get_viewport_screenshot", json!({}));
        assert_eq!((op, a.unwrap()), ("look", json!({"inline": true})));
        let a = mapped("get_viewport_screenshot", json!({"max_size": 256})).1;
        assert_eq!(a.unwrap(), json!({"inline": true, "max": 256}));
    }

    #[test]
    fn object_info_filters_on_the_exact_name() {
        let a = mapped("get_object_info", json!({"name": "Camera"}))
            .1
            .unwrap();
        assert_eq!(a["filter"], "[C]amera");
        assert_eq!(exact_name("a*b?[c]"), "[a][*]b[?][[]c]");
        assert_eq!(exact_name("_x"), "_x");
        assert!(mapped("get_object_info", json!({"name": ""})).1.is_err());
    }

    #[test]
    fn descriptions_are_one_line() {
        for t in &TOOLS {
            assert!(!t.description.contains('\n') && t.description.len() <= 80);
            serde_json::from_str::<Value>(t.schema).unwrap();
        }
    }
}
