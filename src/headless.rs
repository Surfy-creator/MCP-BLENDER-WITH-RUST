//! Headless Blender serving bmcp from a blocking main-thread loop (timers never run
//! under `--background`, see docs/01).

use std::path::Path;
use std::process::Command;

/// `blender --background [file] --python-expr …` importing the add-on package from
/// `addon_parent` (the folder that contains `bmcp/`). The path travels in an environment
/// variable, never inside the Python source.
pub fn command(blender: &Path, addon_parent: &Path, blend: Option<&Path>) -> Command {
    let mut c = Command::new(blender);
    // Never run Python embedded in a .blend, whatever the user preferences say.
    c.args(["--background", "--disable-autoexec"]);
    match blend {
        Some(f) => c.arg(f),
        None => c.arg("--factory-startup"),
    };
    c.args([
        "--python-exit-code",
        "1",
        "--python-expr",
        "import os,sys;sys.path.insert(0,os.environ['BMCP_ADDON_PARENT']);\
         import bmcp;bmcp.serve_blocking()",
    ])
    .env("BMCP_ADDON_PARENT", addon_parent);
    c
}
