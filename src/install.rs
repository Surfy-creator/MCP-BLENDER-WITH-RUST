//! Local setup without the repository: find Blender, install the add-on embedded in this
//! binary as a Blender extension (`bmcp install`), and check the whole chain (`bmcp doctor`).

use crate::bridge::Client;
use crate::session;
use crate::tools::clip;
use serde_json::{Value, json};
use std::ffi::{OsStr, OsString};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::{env, fs};

macro_rules! embed {
    ($($file:literal),* $(,)?) => {
        [$(($file, include_str!(concat!(env!("CARGO_MANIFEST_DIR"), "/addon/bmcp/", $file)))),*]
    };
}

/// Every file of `addon/bmcp/` (a test fails when one is missing here).
const FILES: [(&str, &str); 14] = embed!(
    "LICENSE",
    "__init__.py",
    "blender_manifest.toml",
    "edits.py",
    "files.py",
    "fmt.py",
    "ops.py",
    "paths.py",
    "props.py",
    "pyexec.py",
    "scene.py",
    "server.py",
    "ui.py",
    "wire.py",
);
const MIN_BLENDER: [u32; 2] = [5, 0]; // compositor node groups, strips_all, File Output paths
/// Longest line `doctor` prints.
const LINE: usize = 100;

/// A Blender executable and where it was found.
#[derive(Debug, PartialEq)]
pub struct Found {
    pub path: PathBuf,
    pub via: &'static str,
}

/// `--blender`, else `BLENDER_EXE`, else PATH, else the usual install folders.
pub fn find_blender(flag: Option<&Path>) -> Result<Found, String> {
    let var = |k: &str| env::var_os(k);
    locate(flag, var("BLENDER_EXE"), &candidates(var), Path::is_file)
}

/// An explicit path that does not exist is an error, never a reason to pick another Blender.
fn locate(
    flag: Option<&Path>,
    env_exe: Option<OsString>,
    candidates: &[(PathBuf, &'static str)],
    exists: impl Fn(&Path) -> bool,
) -> Result<Found, String> {
    let explicit = flag
        .map(|p| (p.to_path_buf(), "--blender"))
        .or(env_exe.map(|p| (PathBuf::from(p), "BLENDER_EXE")));
    if let Some((path, via)) = explicit {
        return match exists(&path) {
            true => Ok(Found { path, via }),
            false => Err(format!("{via} {}: no such file", path.display())),
        };
    }
    candidates
        .iter()
        .find(|(p, _)| exists(p))
        .map(|(p, via)| Found {
            path: p.clone(),
            via,
        })
        .ok_or_else(|| "Blender not found: pass --blender EXE or set BLENDER_EXE".into())
}

/// PATH entries first, then this OS's usual install folders.
fn candidates(var: impl Fn(&str) -> Option<OsString>) -> Vec<(PathBuf, &'static str)> {
    let exe = if cfg!(windows) {
        "blender.exe"
    } else {
        "blender"
    };
    let mut out: Vec<_> = var("PATH")
        .map(|p| {
            env::split_paths(&p)
                .filter(|d| d.is_absolute()) // an empty or relative entry means the current folder
                .map(|d| (d.join(exe), "PATH"))
                .collect()
        })
        .unwrap_or_default();
    out.extend(
        install_folders(&var)
            .into_iter()
            .map(|p| (p, "install folder")),
    );
    out
}

fn install_folders(var: &impl Fn(&str) -> Option<OsString>) -> Vec<PathBuf> {
    if cfg!(windows) {
        let mut found = var("ProgramFiles")
            .map(|d| newest_first(&Path::new(&d).join("Blender Foundation")))
            .unwrap_or_default();
        found.extend(
            var("ProgramFiles(x86)")
                .map(|d| Path::new(&d).join(r"Steam\steamapps\common\Blender\blender.exe")),
        );
        found
    } else if cfg!(target_os = "macos") {
        vec!["/Applications/Blender.app/Contents/MacOS/Blender".into()]
    } else {
        vec!["/usr/bin/blender".into(), "/snap/bin/blender".into()]
    }
}

/// `dir/Blender*/blender.exe`, highest version first.
fn newest_first(dir: &Path) -> Vec<PathBuf> {
    let mut found: Vec<(Vec<u32>, PathBuf)> = fs::read_dir(dir)
        .into_iter()
        .flatten()
        .flatten()
        .filter_map(|e| {
            let name = e.file_name().into_string().ok()?;
            let exe = e.path().join("blender.exe");
            name.starts_with("Blender").then(|| (numbers(&name), exe))
        })
        .collect();
    found.sort_by(|a, b| b.0.cmp(&a.0));
    found.into_iter().map(|(_, p)| p).collect()
}

fn numbers(s: &str) -> Vec<u32> {
    s.split(|c: char| !c.is_ascii_digit())
        .filter_map(|n| n.parse().ok())
        .collect()
}

/// Runs Blender to completion; its stdout and stderr, or one error line.
fn run_blender(blender: &Path, args: &[OsString]) -> Result<String, String> {
    let out = Command::new(blender)
        .args(args)
        .stdin(Stdio::null())
        .output()
        .map_err(|e| format!("{}: {e}", blender.display()))?;
    let text =
        String::from_utf8_lossy(&out.stdout).into_owned() + &String::from_utf8_lossy(&out.stderr);
    match out.status.success() {
        true => Ok(text),
        false => Err(last_error(&text)),
    }
}

/// The last error line Blender printed, else its last line.
fn last_error(text: &str) -> String {
    let mut lines = text.lines().map(str::trim).filter(|l| !l.is_empty());
    let line = lines
        .clone()
        .rfind(|l| l.contains("ERROR"))
        .or_else(|| lines.next_back());
    clip(line.unwrap_or("no output"), 160)
}

fn os(args: &[&str]) -> Vec<OsString> {
    args.iter().map(OsString::from).collect()
}

// -- install ----------------------------------------------------------------------------------

/// `bmcp install`: validate, build and install the embedded extension in Blender's
/// `user_default` repository, enable it and save the preferences; then the line that registers
/// bmcp with Claude Code.
pub fn install(flag: Option<&Path>) -> Result<(), String> {
    let blender = find_blender(flag)?;
    crate::say!("ok   Blender ({}): {}", blender.via, blender.path.display());
    let dist = bmcp_home().join("dist");
    let stage = fresh_dir()?;
    let done = stage_and_install(&blender.path, &stage.join("bmcp"), &dist);
    let _ = fs::remove_dir_all(&stage);
    done?;
    crate::say!("register it with Claude Code:\n  {}", claude_add_line()?);
    Ok(())
}

/// `create_dir_all`, private to the user on Unix (the extension's own folders are 0700 too),
/// including a folder that already existed.
fn private_dirs(path: &Path) -> std::io::Result<()> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(path)?;
        fs::set_permissions(path, fs::Permissions::from_mode(0o700))
    }
    #[cfg(not(unix))]
    fs::create_dir_all(path)
}

/// A new, unguessable temp folder: never one that already exists (in a shared temp folder,
/// someone else's files would be packaged as the add-on).
fn fresh_dir() -> Result<PathBuf, String> {
    let dir = env::temp_dir().join(format!("bmcp-install-{}", nonce()?));
    fs::create_dir(&dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    Ok(dir)
}

/// `<bmcp home>/addon`, holding the embedded add-on as `bmcp/` (for `bmcp headless`): one
/// folder per user that is reused, so a killed headless leaves nothing behind. A file is
/// replaced only when it differs, so a running headless never sees it change under it.
pub fn stage_addon() -> Result<PathBuf, String> {
    let parent = bmcp_home().join("addon");
    write_addon(&parent.join("bmcp"))?;
    Ok(parent)
}

/// Writes the embedded add-on into `src` and removes anything else there. `src` and its
/// parent must be real folders, not links (a link would make the cleanup delete, and the
/// writes land, wherever it points); files are replaced by rename, never written through.
fn write_addon(src: &Path) -> Result<(), String> {
    let io = |what: &Path, e: std::io::Error| format!("{}: {e}", what.display());
    let dirs = [src.parent().unwrap_or(src), src];
    for dir in dirs {
        refuse_link(dir)?;
        private_dirs(dir).map_err(|e| io(dir, e))?;
        refuse_link(dir)?;
    }
    // Only the embedded files: anything else (a planted module, stale bytecode, a link) goes.
    for entry in fs::read_dir(src).map_err(|e| io(src, e))?.flatten() {
        let name = entry.file_name();
        if !FILES.iter().any(|(f, _)| name == *f) {
            let path = entry.path();
            let kind = entry.file_type().map_err(|e| io(&path, e))?;
            if is_young_temp(&name, &entry) {
                continue; // another staging is about to rename it into place
            }
            // remove_dir_all never follows links; a link itself is removed, not its target.
            let gone = if kind.is_symlink() {
                fs::remove_file(&path).or_else(|_| fs::remove_dir(&path))
            } else if kind.is_dir() {
                fs::remove_dir_all(&path)
            } else {
                fs::remove_file(&path)
            };
            // Another staging running at the same time may have removed it first.
            if let Err(e) = gone
                && e.kind() != std::io::ErrorKind::NotFound
            {
                return Err(io(&path, e));
            }
        }
    }
    for (name, text) in FILES {
        let path = src.join(name);
        if is_file_with(&path, text) {
            continue;
        }
        if fs::symlink_metadata(&path).is_ok_and(|m| m.is_dir()) {
            fs::remove_dir_all(&path).map_err(|e| io(&path, e))?;
        }
        // A new file under an unguessable name, never one that exists (a planted hard link).
        let tmp = src.join(format!(".{name}.{}.new", nonce()?));
        let written = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&tmp)
            .and_then(|mut f| std::io::Write::write_all(&mut f, text.as_bytes()));
        written.map_err(|e| io(&tmp, e))?;
        if let Err(e) = fs::rename(&tmp, &path) {
            let _ = fs::remove_file(&tmp);
            if !is_file_with(&path, text) {
                return Err(io(&path, e)); // not another staging that got there first
            }
        }
    }
    Ok(())
}

/// A `.<name>.<nonce>.new` file written less than a minute ago (never imported: not a module).
fn is_young_temp(name: &OsStr, entry: &fs::DirEntry) -> bool {
    let temp = name
        .to_str()
        .is_some_and(|n| n.starts_with('.') && n.ends_with(".new"));
    let young = entry
        .metadata()
        .and_then(|m| m.modified())
        .is_ok_and(|t| t.elapsed().is_ok_and(|age| age.as_secs() < 60));
    temp && young && entry.file_type().is_ok_and(|t| t.is_file())
}

fn is_file_with(path: &Path, text: &str) -> bool {
    fs::symlink_metadata(path).is_ok_and(|m| m.is_file())
        && fs::read_to_string(path).ok().as_deref() == Some(text)
}

fn nonce() -> Result<u64, String> {
    let mut bytes = [0u8; 8];
    getrandom::fill(&mut bytes).map_err(|e| e.to_string())?;
    Ok(u64::from_le_bytes(bytes))
}

/// An error when `dir` is a symbolic link or a junction.
fn refuse_link(dir: &Path) -> Result<(), String> {
    match fs::symlink_metadata(dir) {
        Ok(m) if m.file_type().is_symlink() => Err(format!(
            "{} is a link: remove it, bmcp writes only into a real folder",
            dir.display()
        )),
        _ => Ok(()),
    }
}

fn stage_and_install(blender: &Path, src: &Path, dist: &Path) -> Result<(), String> {
    let io = |what: &Path, e: std::io::Error| format!("{}: {e}", what.display());
    write_addon(src)?;
    fs::create_dir_all(dist).map_err(|e| io(dist, e))?;
    let zip = dist.join(zip_name()?);
    let _ = fs::remove_file(&zip); // a stale zip must not pass for a fresh build
    for (label, args, success) in steps(src, dist, &zip) {
        let out = run_blender(blender, &args).map_err(|e| format!("{label}: {e}"))?;
        if success.is_some_and(|s| !out.to_lowercase().contains(&s)) {
            return Err(format!("{label}: {}", last_error(&out)));
        }
        crate::say!("ok   {label}");
    }
    Ok(())
}

/// Each Blender step, its arguments, and the lowercase text its output must hold
/// (`install-file` exits 0 even when it fails; it says `Installed` or `Reinstalled "bmcp"`).
fn steps(
    src: &Path,
    dist: &Path,
    zip: &Path,
) -> [(&'static str, Vec<OsString>, Option<String>); 4] {
    let args = |parts: &[&OsStr]| parts.iter().map(|p| p.to_os_string()).collect();
    let s = OsStr::new;
    let ext = [s("--factory-startup"), s("--command"), s("extension")];
    let (src, dist, zip) = (src.as_os_str(), dist.as_os_str(), zip.as_os_str());
    let installed = format!("installed \"{}\"", manifest("id").unwrap_or("bmcp"));
    [
        (
            "validate",
            args(&[&ext[..], &[s("validate"), src]].concat()),
            None,
        ),
        (
            "build",
            args(
                &[
                    &ext[..],
                    &[s("build"), s("--source-dir"), src, s("--output-dir"), dist],
                ]
                .concat(),
            ),
            None,
        ),
        (
            "install",
            args(
                &[
                    &ext[1..],
                    &[
                        s("install-file"),
                        s("-r"),
                        s("user_default"),
                        s("--enable"),
                        zip,
                    ],
                ]
                .concat(),
            ),
            Some(installed),
        ),
        (
            // `install-file --enable` does not save the preferences: a fresh profile would
            // start Blender with bmcp installed but off.
            "enable",
            args(&[
                s("--background"),
                s("--disable-autoexec"),
                s("--python-expr"),
                s(ENABLE_EXPR),
            ]),
            Some("bmcp-enabled=1".into()),
        ),
    ]
}

/// Enables bmcp from the user's preferences and saves them; prints `bmcp-enabled=1` on success.
/// (Checks the very module it enabled, unlike `ENABLED_EXPR`, which accepts any repository.)
const ENABLE_EXPR: &str = "import bpy,sys;m='bl_ext.user_default.bmcp';\
    bpy.ops.preferences.addon_enable(module=m);bpy.ops.wm.save_userpref();\
    sys.stdout.write('bmcp-enabled=%d\\n' % (m in bpy.context.preferences.addons))";

/// `<id>-<version>.zip`, the name Blender's `extension build` gives the package.
fn zip_name() -> Result<String, String> {
    match (manifest("id"), manifest("version")) {
        (Some(id), Some(version)) => Ok(format!("{id}-{version}.zip")),
        _ => Err("embedded blender_manifest.toml lacks id or version".into()),
    }
}

/// A top-level `key = "value"` of the embedded manifest.
fn manifest(key: &str) -> Option<&'static str> {
    let (_, text) = FILES.iter().find(|(n, _)| *n == "blender_manifest.toml")?;
    text.lines().find_map(|l| {
        let rest = l.strip_prefix(key)?.trim_start().strip_prefix('=')?.trim();
        rest.strip_prefix('"')?.strip_suffix('"')
    })
}

/// The folder holding `sessions/` (`$BMCP_HOME` or its default).
fn bmcp_home() -> PathBuf {
    let sessions = session::dir();
    sessions
        .parent()
        .map_or(sessions.clone(), Path::to_path_buf)
}

fn claude_add_line() -> Result<String, String> {
    let exe = env::current_exe().map_err(|e| format!("bmcp path: {e}"))?;
    Ok(format!(
        "claude mcp add -s user bmcp -- \"{}\" mcp",
        exe.display()
    ))
}

// -- doctor -----------------------------------------------------------------------------------

/// One check: `Ok(what was found)` or `Err(what is wrong; fix)`.
type Check = Result<String, String>;

/// `bmcp doctor`: one line per check; `Err` when any failed.
pub fn doctor(flag: Option<&Path>) -> Result<(), String> {
    let mut failed = 0;
    let mut show = |c: Check| {
        failed += usize::from(c.is_err());
        crate::say!("{}", line(&c));
    };
    let blender = find_blender(flag);
    show(blender_check(&blender));
    show(match &blender {
        Ok(b) => extension_check(&b.path),
        Err(_) => Err("extension: not checked without Blender".into()),
    });
    let (sessions, ping) = session_checks(&session::dir());
    show(sessions);
    show(ping);
    show(claude_check());
    match failed {
        0 => Ok(()),
        n => Err(format!("{n} check(s) failed")),
    }
}

/// `ok   …` / `FAIL …`, at most `LINE` chars (a long path loses its middle).
fn line(c: &Check) -> String {
    let (tag, text) = match c {
        Ok(t) => ("ok  ", t),
        Err(t) => ("FAIL", t),
    };
    let full: Vec<char> = format!("{tag} {text}").chars().collect();
    if full.len() <= LINE {
        return full.into_iter().collect();
    }
    let keep = LINE - 3;
    let head: String = full[..keep * 3 / 5].iter().collect();
    let tail: String = full[full.len() - (keep - keep * 3 / 5)..].iter().collect();
    format!("{head}...{tail}")
}

fn blender_check(found: &Result<Found, String>) -> Check {
    let b = found.as_ref().map_err(|e| e.clone())?;
    let out = run_blender(&b.path, &os(&["--version"]))?;
    let version = parse_version(&out).ok_or("Blender --version: no version line")?;
    let shown = format!("Blender {version} ({}): {}", b.via, b.path.display());
    match numbers(version)[..] >= MIN_BLENDER[..] {
        true => Ok(shown),
        false => Err(format!("{shown}; fix: install Blender 5.0 or later")),
    }
}

/// `5.3.1` from the `Blender 5.3.1` line of `blender --version`.
fn parse_version(out: &str) -> Option<&str> {
    out.lines()
        .find_map(|l| l.trim().strip_prefix("Blender "))
        .and_then(|v| v.split_whitespace().next())
}

/// Verified with `blender --command extension list`: it reads the extension repositories of
/// the active profile (`BLENDER_USER_RESOURCES` included), no network.
fn extension_check(blender: &Path) -> Check {
    let args = os(&["--factory-startup", "--command", "extension", "list"]);
    let out = run_blender(blender, &args).map_err(|e| format!("extension list: {e}"))?;
    if !out.lines().any(|l| l.trim_start().starts_with("bmcp [")) {
        return Err("extension bmcp not installed; fix: bmcp install".into());
    }
    // `extension list` does not say enabled: ask Blender with the user's own preferences.
    let args = os(&[
        "--background",
        "--disable-autoexec",
        "--python-expr",
        ENABLED_EXPR,
    ]);
    let out = run_blender(blender, &args).map_err(|e| format!("extension state: {e}"))?;
    match out.lines().any(|l| l.trim() == "bmcp-enabled=1") {
        true => Ok("extension bmcp installed and enabled".into()),
        false => Err(
            "extension bmcp installed but disabled; fix: enable it in Preferences > Add-ons".into(),
        ),
    }
}

const ENABLED_EXPR: &str = "import bpy,sys;sys.stdout.write('bmcp-enabled=%d\\n' % \
    any(k.rsplit('.', 1)[-1] == 'bmcp' for k in bpy.context.preferences.addons.keys()))";

/// Session files of `dir`: each live one answers; a gone one is removed (`Client::connect_in`).
/// Then a ping through the first live one.
fn session_checks(dir: &Path) -> (Check, Check) {
    let all = session::list(dir);
    let live: Vec<Client> = all
        .iter()
        .filter_map(|s| Client::connect_in(dir, Some(&s.pid.to_string())).ok())
        .collect();
    let stale = all.iter().filter(|s| !s.path.exists()).count();
    let sessions = Ok(format!(
        "sessions: {} file(s), {} live, {stale} stale removed: {}",
        all.len(),
        live.len(),
        dir.display()
    ));
    let ping = match live.into_iter().next() {
        Some(mut c) => c
            .call("ping", json!({}))
            .map(|v| {
                format!(
                    "ping pid {}: Blender {}",
                    c.pid,
                    v["blender"].as_str().unwrap_or("?")
                )
            })
            .map_err(|e| format!("ping pid {}: {}", c.pid, clip(&e, 60))),
        None => Err("ping: no live Blender; fix: enable bmcp in Blender, or bmcp headless".into()),
    };
    (sessions, ping)
}

/// Read-only: `~/.claude.json` (user and local scopes) and `./.mcp.json` (project scope).
fn claude_check() -> Check {
    let read = |p: Option<PathBuf>| -> Value {
        p.and_then(|p| fs::read(p).ok())
            .and_then(|b| serde_json::from_slice(&b).ok())
            .unwrap_or(Value::Null)
    };
    let home = env::var_os("USERPROFILE").or_else(|| env::var_os("HOME"));
    let user = read(home.map(|h| Path::new(&h).join(".claude.json")));
    let cwd = env::current_dir().ok();
    let project = read(cwd.as_ref().map(|d| d.join(".mcp.json")));
    let cwd = cwd.map(|d| d.display().to_string()).unwrap_or_default();
    match registered(&user, &project, &cwd) {
        Some(scope) => Ok(format!("Claude Code: bmcp registered ({scope} scope)")),
        None => {
            Err("Claude Code: bmcp not registered; fix: the claude line of bmcp install".into())
        }
    }
}

/// The scope that registers a server named bmcp or running a bmcp executable.
fn registered(user: &Value, project: &Value, cwd: &str) -> Option<&'static str> {
    let has = |v: &Value| {
        v["mcpServers"].as_object().is_some_and(|m| {
            m.iter().any(|(k, s)| {
                k == "bmcp" || s["command"].as_str().is_some_and(|c| c.contains("bmcp"))
            })
        })
    };
    let same_dir = |k: &str| match cfg!(windows) {
        true => k
            .replace('\\', "/")
            .eq_ignore_ascii_case(&cwd.replace('\\', "/")),
        false => k == cwd,
    };
    let local = user["projects"]
        .as_object()
        .is_some_and(|p| p.iter().any(|(k, v)| same_dir(k) && has(v)));
    [
        (has(user), "user"),
        (local, "local"),
        (has(project), "project"),
    ]
    .into_iter()
    .find_map(|(yes, scope)| yes.then_some(scope))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Makes `link` a directory link to `target` (a junction on Windows: no privilege needed).
    fn dir_link(target: &Path, link: &Path) {
        #[cfg(unix)]
        std::os::unix::fs::symlink(target, link).unwrap();
        #[cfg(windows)]
        assert!(
            Command::new("cmd")
                .args(["/C", "mklink", "/J"])
                .arg(link)
                .arg(target)
                .stdout(Stdio::null())
                .status()
                .unwrap()
                .success()
        );
    }

    #[test]
    fn staging_never_works_through_a_link() {
        let dir = env::temp_dir().join(format!("bmcp-link-test-{}", std::process::id()));
        let victim = dir.join("victim");
        fs::create_dir_all(&victim).unwrap();
        fs::write(victim.join("keep.txt"), "mine").unwrap();
        fs::create_dir_all(dir.join("a")).unwrap();
        // The add-on folder itself, then its parent, as links to the victim.
        dir_link(&victim, &dir.join("a").join("bmcp"));
        dir_link(&victim, &dir.join("b"));
        for src in [dir.join("a").join("bmcp"), dir.join("b").join("bmcp")] {
            let err = write_addon(&src).unwrap_err();
            assert!(err.contains("is a link"), "{err}");
        }
        assert_eq!(fs::read_to_string(victim.join("keep.txt")).unwrap(), "mine");
        assert_eq!(fs::read_dir(&victim).unwrap().count(), 1);
        // A link inside the add-on folder is removed, not followed.
        let real = dir.join("c").join("bmcp");
        fs::create_dir_all(&real).unwrap();
        dir_link(&victim, &real.join("inner"));
        write_addon(&real).unwrap();
        assert!(!real.join("inner").exists());
        assert_eq!(fs::read_to_string(victim.join("keep.txt")).unwrap(), "mine");
        // A hard link to an outside file is replaced, the outside file left as it was.
        let outside = dir.join("outside.py");
        fs::write(&outside, "mine").unwrap();
        fs::remove_file(real.join(FILES[1].0)).unwrap();
        fs::hard_link(&outside, real.join(FILES[1].0)).unwrap();
        write_addon(&real).unwrap();
        assert_eq!(fs::read_to_string(&outside).unwrap(), "mine");
        assert_eq!(
            fs::read_to_string(real.join(FILES[1].0)).unwrap(),
            FILES[1].1
        );
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn staging_replaces_a_folder_named_like_a_file_and_runs_in_parallel() {
        let dir = env::temp_dir().join(format!("bmcp-par-test-{}", std::process::id()));
        let src = dir.join("bmcp");
        fs::create_dir_all(src.join(FILES[1].0).join("sub")).unwrap();
        write_addon(&src).unwrap();
        assert_eq!(
            fs::read_to_string(src.join(FILES[1].0)).unwrap(),
            FILES[1].1
        );
        fs::write(src.join(FILES[2].0), "old").unwrap();
        let runs: Vec<_> = (0..4)
            .map(|_| {
                let src = src.clone();
                std::thread::spawn(move || write_addon(&src))
            })
            .collect();
        for run in runs {
            run.join().unwrap().unwrap();
        }
        let names = fs::read_dir(&src).unwrap().count();
        assert_eq!(names, FILES.len(), "no temp file left");
        assert_eq!(
            fs::read_to_string(src.join(FILES[2].0)).unwrap(),
            FILES[2].1
        );
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn staging_removes_what_is_not_the_add_on() {
        let dir = env::temp_dir().join(format!("bmcp-stage-test-{}", std::process::id()));
        let src = dir.join("bmcp");
        fs::create_dir_all(src.join("__pycache__")).unwrap();
        fs::write(src.join("evil.py"), "x").unwrap();
        fs::write(src.join("__pycache__").join("ops.cpython-313.pyc"), "x").unwrap();
        fs::write(src.join(FILES[0].0), "changed").unwrap();
        write_addon(&src).unwrap();
        let mut names: Vec<_> = fs::read_dir(&src)
            .unwrap()
            .map(|e| e.unwrap().file_name().into_string().unwrap())
            .collect();
        names.sort();
        let mut want: Vec<_> = FILES.iter().map(|(f, _)| f.to_string()).collect();
        want.sort();
        assert_eq!(names, want);
        assert_eq!(
            fs::read_to_string(src.join(FILES[0].0)).unwrap(),
            FILES[0].1
        );
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn every_addon_file_is_embedded() {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("addon/bmcp");
        let mut on_disk: Vec<String> = fs::read_dir(dir)
            .unwrap()
            .flatten()
            .filter(|e| e.file_type().unwrap().is_file())
            .map(|e| e.file_name().into_string().unwrap())
            .filter(|n| !n.ends_with(".pyc"))
            .collect();
        on_disk.sort();
        let mut embedded: Vec<&str> = FILES.iter().map(|(n, _)| *n).collect();
        embedded.sort();
        assert_eq!(on_disk, embedded, "update FILES in src/install.rs");
    }

    #[test]
    fn zip_name_comes_from_the_manifest() {
        let name = zip_name().unwrap();
        assert!(
            name.starts_with("bmcp-") && name.ends_with(".zip"),
            "{name}"
        );
        assert_eq!(manifest("schema"), None);
    }

    #[test]
    fn explicit_paths_win_and_must_exist() {
        let c = [(PathBuf::from("/p/blender"), "PATH")];
        let yes = |_: &Path| true;
        let f = locate(Some(Path::new("/x/b")), Some("/e/b".into()), &c, yes).unwrap();
        assert_eq!((f.path, f.via), (PathBuf::from("/x/b"), "--blender"));
        let f = locate(None, Some("/e/b".into()), &c, yes).unwrap();
        assert_eq!(f.via, "BLENDER_EXE");
        let e = locate(None, Some("/e/b".into()), &c, |p| p != Path::new("/e/b"));
        assert!(e.unwrap_err().starts_with("BLENDER_EXE /e/b"));
        assert_eq!(locate(None, None, &c, yes).unwrap().via, "PATH");
        assert!(
            locate(None, None, &c, |_| false)
                .unwrap_err()
                .contains("--blender")
        );
    }

    #[test]
    fn path_comes_before_install_folders() {
        let (a, b) = (env::temp_dir().join("a"), env::temp_dir().join("b"));
        let empty = PathBuf::new(); // an empty entry would mean the current folder
        let path = env::join_paths([&a, &empty, &b]).unwrap();
        let c = candidates(|k| (k == "PATH").then(|| path.clone()));
        assert_eq!((c[0].1, c[1].1), ("PATH", "PATH"));
        assert!(c[0].0.starts_with(&a) && c[1].0.starts_with(&b));
        assert!(c[2..].iter().all(|(_, via)| *via == "install folder"));
    }

    #[test]
    fn steps_run_in_order_with_the_verified_flags() {
        let (src, dist, zip) = (Path::new("s"), Path::new("d"), Path::new("d/b.zip"));
        let s = steps(src, dist, zip);
        let args = |i: usize| s[i].1.join(OsString::from(" ").as_os_str());
        assert_eq!(args(0), "--factory-startup --command extension validate s");
        assert_eq!(
            args(1),
            "--factory-startup --command extension build --source-dir s --output-dir d"
        );
        assert_eq!(
            args(2),
            "--command extension install-file -r user_default --enable d/b.zip"
        );
        assert_eq!(s[2].2.as_deref(), Some("installed \"bmcp\""));
        let enable = args(3).into_string().unwrap();
        assert!(enable.starts_with("--background --disable-autoexec --python-expr "));
        assert_eq!(s[3].2.as_deref(), Some("bmcp-enabled=1"));
    }

    #[test]
    fn version_line_and_minimum() {
        let out = "Read prefs\nBlender 5.3.1\n\tbuild date: x\n";
        assert_eq!(parse_version(out), Some("5.3.1"));
        assert_eq!(parse_version("Blender 4.2.0 LTS"), Some("4.2.0"));
        assert!(numbers("5.10.0")[..] >= MIN_BLENDER[..]);
        assert!(numbers("4.5.3")[..] < MIN_BLENDER[..]);
    }

    #[test]
    fn registration_scopes() {
        let server = json!({"mcpServers": {"blender": {"command": "C:/t/bmcp.exe"}}});
        assert_eq!(registered(&server, &Value::Null, "/w"), Some("user"));
        let local = json!({"projects": {"/w": {"mcpServers": {"bmcp": {}}}}});
        assert_eq!(registered(&local, &Value::Null, "/w"), Some("local"));
        assert_eq!(registered(&local, &Value::Null, "/other"), None);
        assert_eq!(registered(&Value::Null, &server, "/w"), Some("project"));
        let other = json!({"mcpServers": {"x": {"command": "node"}}});
        assert_eq!(registered(&other, &other, "/w"), None);
    }

    #[test]
    fn lines_fit_and_keep_both_ends() {
        let long = format!("Blender 5.3.1 (PATH): C:/{}/blender.exe", "x".repeat(200));
        let l = line(&Ok(long));
        assert_eq!(l.chars().count(), LINE);
        assert!(l.starts_with("ok   Blender 5.3.1") && l.ends_with("x/blender.exe"));
        assert_eq!(line(&Err("é".into())), "FAIL é");
    }

    #[test]
    fn last_error_prefers_error_lines() {
        assert_eq!(
            last_error("a\nERROR bad zip\nSTATUS done\n"),
            "ERROR bad zip"
        );
        assert_eq!(last_error("a\n  last  \n\n"), "last");
        assert_eq!(last_error(""), "no output");
    }
}
