use bmcp::{bridge::Client, headless, install, mcp, tools};
use serde_json::{Value, json};
use std::path::{Path, PathBuf};
use std::process::{ExitCode, Stdio};

const USAGE: &str = "usage: bmcp <scene|ops|look|py|help> ['<json>'|@file.json]
       bmcp ops '[[op,{args}],...]'
       bmcp mcp [--compat]            MCP server on stdio; --compat adds community tool names
       bmcp ping                      check the link to Blender
       bmcp install [--blender EXE]   install the add-on into Blender (no repo needed)
       bmcp doctor [--blender EXE]    check Blender, add-on, sessions, Claude Code
       bmcp headless [--blender EXE] [--addon DIR] [--py on|off] [file.blend]";

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let result = match args.first().map(String::as_str) {
        None | Some("-h" | "--help") => Err(USAGE.to_string()),
        Some("headless") => run_headless(&args[1..]),
        Some("mcp") => match &args[1..] {
            [] => mcp::serve(false).map_err(|e| e.to_string()),
            [c] if c == "--compat" => mcp::serve(true).map_err(|e| e.to_string()),
            _ => Err(format!("mcp takes only --compat\n{USAGE}")),
        },
        Some("install") => blender_flag(&args[1..]).and_then(|b| install::install(b.as_deref())),
        Some("doctor") => blender_flag(&args[1..]).and_then(|b| install::doctor(b.as_deref())),
        Some("ping") => ping(),
        Some(tool) => cli_tool(tool, args.get(1).map(String::as_str)),
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("bmcp: {e}");
            ExitCode::FAILURE
        }
    }
}

/// Same text as the MCP tool. A bare JSON array is the `ops` list itself.
fn cli_tool(tool: &str, arg: Option<&str>) -> Result<(), String> {
    let args = match arg {
        None => json!({}),
        Some(a) => {
            let text = match a.strip_prefix('@') {
                Some(path) => std::fs::read_to_string(path).map_err(|e| format!("{path}: {e}"))?,
                None => a.to_string(),
            };
            match serde_json::from_str(&text).map_err(|e| format!("args: {e}"))? {
                Value::Array(ops) => json!({ "ops": ops }),
                v => v,
            }
        }
    };
    bmcp::say!("{}", tools::call(tool, args)?.text);
    Ok(())
}

fn ping() -> Result<(), String> {
    let mut c = Client::connect_default()?;
    let v = c.call("ping", json!({}))?;
    bmcp::say!("pid {} · {}", c.pid, tools::render(v));
    Ok(())
}

/// The only option of `install` and `doctor`: `--blender EXE`.
fn blender_flag(args: &[String]) -> Result<Option<PathBuf>, String> {
    match args {
        [] => Ok(None),
        [flag, exe] if flag == "--blender" => Ok(Some(PathBuf::from(exe))),
        _ => Err(format!("only option: --blender EXE\n{USAGE}")),
    }
}

fn run_headless(args: &[String]) -> Result<(), String> {
    let mut blender = None;
    let mut addon = std::env::var_os("BMCP_ADDON_PARENT").map(PathBuf::from);
    let mut blend = None;
    let mut py = "off";
    let mut it = args.iter();
    while let Some(a) = it.next() {
        let mut value = || {
            it.next()
                .map(PathBuf::from)
                .ok_or(format!("{a} needs a value"))
        };
        match a.as_str() {
            "--blender" => blender = Some(value()?),
            "--addon" => addon = Some(value()?),
            "--py" => match it.next().map(String::as_str) {
                Some(m @ ("on" | "off")) => py = m,
                _ => return Err("--py takes on or off".into()),
            },
            f if f.starts_with('-') => return Err(format!("unknown option {f}\n{USAGE}")),
            f if blend.is_none() => blend = Some(PathBuf::from(f)),
            f => return Err(format!("unexpected argument {f}\n{USAGE}")),
        }
    }
    let blender = install::find_blender(blender.as_deref())?.path;
    // Without --addon: the add-on embedded in this binary, staged in a fresh folder.
    let staged = match addon {
        Some(_) => None,
        None => Some(install::stage_addon()?),
    };
    let addon = addon.or(staged.clone()).expect("one of them is set");
    let done = serve(&blender, &addon, blend.as_deref(), py);
    if let Some(dir) = staged {
        let _ = std::fs::remove_dir_all(dir);
    }
    done
}

fn serve(blender: &Path, addon: &Path, blend: Option<&Path>, py: &str) -> Result<(), String> {
    // Blender holds the read end of this pipe: when bmcp ends (even killed), it sees EOF and
    // stops, so a headless Blender never outlives the bmcp that started it.
    let mut child = headless::command(blender, addon, blend)
        .env("BMCP_PY", py)
        .env("BMCP_WATCH_STDIN", "1")
        .stdin(Stdio::piped())
        .spawn()
        .map_err(|e| format!("{}: {e}", blender.display()))?;
    let _pipe = child.stdin.take();
    let status = child.wait().map_err(|e| e.to_string())?;
    status
        .success()
        .then_some(())
        .ok_or_else(|| format!("Blender exited with {status}"))
}
