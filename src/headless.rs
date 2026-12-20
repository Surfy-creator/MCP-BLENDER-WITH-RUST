//! Headless Blender serving bmcp from a blocking main-thread loop (timers never run
//! under `--background`, see docs/01).

use std::path::Path;
use std::process::Command;

/// `blender --background [file] --python-expr …` loading the add-on package from
/// `addon_parent/bmcp` by its path: the folder is never put on `sys.path`, so no other file
/// beside it can be imported, and no bytecode is written there. The path travels in an
/// environment variable, never inside the Python source.
pub fn command(blender: &Path, addon_parent: &Path, blend: Option<&Path>) -> Command {
    let mut c = Command::new(blender);
    // Never run Python embedded in a .blend, whatever the user preferences say.
    c.args(["--background", "--disable-autoexec"]);
    match blend {
        Some(f) => c.arg(f),
        None => c.arg("--factory-startup"),
    };
    c.args(["--python-exit-code", "1", "--python-expr", LOAD_AND_SERVE])
        .env("BMCP_ADDON_PARENT", addon_parent);
    c
}

const LOAD_AND_SERVE: &str = "import importlib.util as u,os,sys;sys.dont_write_bytecode=True;\
    d=os.path.join(os.environ['BMCP_ADDON_PARENT'],'bmcp');\
    s=u.spec_from_file_location('bmcp',os.path.join(d,'__init__.py'),submodule_search_locations=[d]);\
    m=u.module_from_spec(s);sys.modules['bmcp']=m;s.loader.exec_module(m);m.serve_blocking()";
