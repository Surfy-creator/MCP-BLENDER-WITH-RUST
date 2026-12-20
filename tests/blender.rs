//! Against a real headless Blender: `BLENDER_EXE=<blender> cargo test -- --ignored`.

use bmcp::bridge::Client;
use bmcp::{headless, proto, session};
use serde_json::{Value, json};
use std::io::Write;
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

fn blender_exe() -> PathBuf {
    std::env::var_os("BLENDER_EXE")
        .expect("set BLENDER_EXE")
        .into()
}

fn addon_parent() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("addon")
}

/// A fresh folder for one test's session files, removed with its Blenders.
struct Home {
    dir: PathBuf,
    blenders: Vec<Child>,
}

impl Home {
    fn new(name: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("bmcp-it-{name}-{}", std::process::id()));
        std::fs::create_dir(&dir).expect("fresh test folder");
        Self {
            dir,
            blenders: Vec::new(),
        }
    }

    fn sessions(&self) -> PathBuf {
        self.dir.join("sessions")
    }

    /// Starts one more headless Blender and returns its session once written.
    fn spawn(&mut self) -> session::Session {
        let before = session::list(&self.sessions()).len();
        let child = headless::command(&blender_exe(), &addon_parent(), None)
            .env("BMCP_HOME", &self.dir)
            .stdout(Stdio::null())
            .spawn()
            .expect("start Blender");
        let pid = child.id();
        self.blenders.push(child);
        let deadline = Instant::now() + Duration::from_secs(60);
        loop {
            let all = session::list(&self.sessions());
            if all.len() > before
                && let Some(s) = all.into_iter().find(|s| s.pid == pid)
            {
                return s;
            }
            assert!(Instant::now() < deadline, "no session file after 60 s");
            std::thread::sleep(Duration::from_millis(200));
        }
    }

    /// Starts `bmcp headless --py <py>` (its Blender lives as long as that bmcp); returns the
    /// bmcp pid and the Blender session.
    fn spawn_bmcp(&mut self, py: &str) -> (u32, session::Session) {
        let child = Command::new(env!("CARGO_BIN_EXE_bmcp"))
            .args(["headless", "--py", py])
            .env("BMCP_HOME", &self.dir)
            // Blender's own temp folder goes with the test's, even when the test kills it.
            .env("TEMP", &self.dir)
            .env("TMP", &self.dir)
            .env("BLENDER_EXE", blender_exe())
            .env_remove("BMCP_ADDON_PARENT") // the add-on embedded in the binary, as users get it
            .stdout(Stdio::null())
            .spawn()
            .expect("start bmcp headless");
        let pid = child.id();
        self.blenders.push(child);
        let deadline = Instant::now() + Duration::from_secs(60);
        loop {
            if let Some(s) = session::list(&self.sessions()).into_iter().next() {
                return (pid, s);
            }
            assert!(Instant::now() < deadline, "no session from bmcp headless");
            std::thread::sleep(Duration::from_millis(200));
        }
    }

    fn kill(&mut self, pid: u32) {
        let c = self.blenders.iter_mut().find(|c| c.id() == pid).unwrap();
        c.kill().unwrap();
        c.wait().unwrap();
    }
}

impl Drop for Home {
    fn drop(&mut self) {
        for c in &mut self.blenders {
            let _ = c.kill();
            let _ = c.wait();
        }
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

fn executed(s: &session::Session) -> u64 {
    let v: Value = Client::connect(s).unwrap().call("ping", json!({})).unwrap();
    v["executed"].as_u64().unwrap()
}

#[test]
#[ignore = "needs BLENDER_EXE"]
fn bridge_against_real_blender() {
    let mut home = Home::new("bridge");
    let s = home.spawn();

    // Authenticated round trip, and a one-line error for an unknown op.
    let mut c = Client::connect(&s).unwrap();
    let v = c.call("ping", json!({})).unwrap();
    assert!(v["blender"].as_str().unwrap().starts_with('5'), "{v}");
    let err = c.call("nope", json!({})).unwrap_err();
    assert!(err.len() <= 200 && err.contains("unknown op"), "{err}");
    let before = executed(&s);

    // Wrong key: refused, nothing executed.
    let mut wrong = s.clone();
    wrong.key[0] ^= 1;
    assert!(Client::connect(&wrong).is_err());

    // HTTP before the handshake, then an oversized frame after it: dropped, Blender alive.
    let mut raw = TcpStream::connect(("127.0.0.1", s.port)).unwrap();
    raw.write_all(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
        .unwrap();
    drop(raw);
    let mut raw = TcpStream::connect(("127.0.0.1", s.port)).unwrap();
    proto::client_handshake(&mut raw, &s.key).unwrap();
    raw.write_all(&u32::MAX.to_be_bytes()).unwrap();
    raw.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
    assert!(proto::read_frame(&mut raw, 1024).is_err());

    // Only the ping of `executed` itself ran in between.
    assert_eq!(executed(&s), before + 1);

    // 40 silent sockets (more than the add-on's pending limit) do not lock a client out.
    let stalled: Vec<TcpStream> = (0..40)
        .map(|_| TcpStream::connect(("127.0.0.1", s.port)).unwrap())
        .collect();
    assert_eq!(executed(&s), before + 2);
    drop(stalled);
}

fn bmcp(home: &Home, args: &[&str]) -> std::process::Output {
    Command::new(env!("CARGO_BIN_EXE_bmcp"))
        .args(args)
        .env("BMCP_HOME", &home.dir)
        .env_remove("BMCP_PID")
        .output()
        .unwrap()
}

/// One stdio MCP session (`bmcp mcp` plus `flags`): each request line in, every reply out.
fn mcp_session(home: &Home, flags: &[&str], requests: &[Value]) -> Vec<Value> {
    let mut child = Command::new(env!("CARGO_BIN_EXE_bmcp"))
        .arg("mcp")
        .args(flags)
        .env("BMCP_HOME", &home.dir)
        .env_remove("BMCP_PID")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut stdin = child.stdin.take().unwrap();
    for r in requests {
        writeln!(stdin, "{r}").unwrap();
    }
    drop(stdin);
    let out = child.wait_with_output().unwrap();
    String::from_utf8(out.stdout)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect()
}

#[test]
#[ignore = "needs BLENDER_EXE"]
fn mcp_and_cli_give_the_same_text() {
    let mut home = Home::new("mcp");
    home.spawn();
    // Modern requests carry the protocol version and capabilities in `_meta`.
    let meta = json!({"io.modelcontextprotocol/protocolVersion":"2026-07-28",
        "io.modelcontextprotocol/clientCapabilities":{}});
    let call = |id: u32, name: &str, args: Value| {
        json!({"jsonrpc":"2.0","id":id,"method":"tools/call",
            "params":{"name":name,"arguments":args}})
    };
    let replies = mcp_session(
        &home,
        &[],
        &[
            json!({"jsonrpc":"2.0","id":0,"method":"initialize",
                "params":{"protocolVersion":"2025-11-25","capabilities":{},
                "clientInfo":{"name":"test","version":"0"}}}),
            json!({"jsonrpc":"2.0","method":"notifications/initialized"}),
            json!({"jsonrpc":"2.0","id":1,"method":"tools/list"}),
            call(2, "help", json!({})),
            call(3, "ops", json!({"ops":[["nope",{}],["nope",{}]]})),
            call(4, "py", json!({"code":"1"})),
            json!({"jsonrpc":"2.0","id":5,"method":"server/discover","params":{"_meta":meta}}),
            json!({"jsonrpc":"2.0","id":6,"method":"tools/call",
                "params":{"name":"help","arguments":{},"_meta":meta}}),
        ],
    );
    assert_eq!(replies.len(), 7, "{replies:?}"); // the notification gets no reply
    let text = |i: usize| replies[i]["result"]["content"][0]["text"].as_str().unwrap();
    for (i, r) in replies.iter().enumerate() {
        eprintln!("reply {i}: {} bytes", r.to_string().len());
    }

    let cli = bmcp(&home, &["help"]);
    assert!(cli.status.success());
    assert_eq!(String::from_utf8_lossy(&cli.stdout).trim_end(), text(2));
    assert_eq!(text(6), text(2));
    assert_eq!(
        replies[5]["result"]["supportedVersions"],
        json!(["2026-07-28"])
    );

    // A failed batch is an error for both faces, with the same text.
    assert_eq!(replies[3]["result"]["isError"], true);
    assert_eq!(
        text(3),
        "op 0: KeyError: unknown op 'nope'; help lists ops; 0 done, rest not run"
    );
    let cli = bmcp(&home, &["ops", r#"[["nope",{}],["nope",{}]]"#]);
    assert!(!cli.status.success());
    let err = String::from_utf8_lossy(&cli.stderr);
    assert_eq!(err.trim_end().strip_prefix("bmcp: "), Some(text(3)));

    // Not served yet by the add-on: an error result, one line, ≤ 200 bytes.
    assert_eq!(replies[4]["result"]["isError"], true);
    assert!(text(4).len() <= 200 && !text(4).contains('\n'));
}

#[test]
#[ignore = "needs BLENDER_EXE"]
fn connect_flood_does_not_lock_clients_out() {
    let mut home = Home::new("flood");
    let s = home.spawn();
    let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let flooders: Vec<_> = (0..16)
        .map(|_| {
            let stop = stop.clone();
            let port = s.port;
            std::thread::spawn(move || {
                let mut held = std::collections::VecDeque::new();
                while !stop.load(std::sync::atomic::Ordering::Relaxed) {
                    if let Ok(c) = TcpStream::connect(("127.0.0.1", port)) {
                        held.push_back(c);
                    }
                    if held.len() > 300 {
                        held.pop_front();
                    }
                }
            })
        })
        .collect();
    std::thread::sleep(Duration::from_secs(1));
    let ok = (0..3)
        .filter(|_| {
            std::thread::sleep(Duration::from_millis(300));
            Client::connect(&s)
                .map_err(|e| e.to_string())
                .and_then(|mut c| c.call("ping", json!({})))
                .is_ok()
        })
        .count();
    stop.store(true, std::sync::atomic::Ordering::Relaxed);
    for f in flooders {
        f.join().unwrap();
    }
    assert_eq!(ok, 3, "pings refused during the flood");
}

#[test]
#[ignore = "needs BLENDER_EXE"]
fn dead_session_is_skipped_and_removed() {
    let mut home = Home::new("stale");
    let older = home.spawn();
    let newer = home.spawn();
    home.kill(newer.pid); // its session file stays behind, newest first in the list
    assert!(newer.path.exists());

    let t = Instant::now();
    let c = Client::connect_in(&home.sessions(), None).unwrap();
    assert_eq!(c.pid, older.pid);
    assert!(!newer.path.exists(), "stale session file not removed");
    eprintln!("dead session skipped in {:?}", t.elapsed());
}

#[test]
#[ignore = "needs BLENDER_EXE"]
fn register_is_inert_in_background() {
    let home = Home::new("register");
    let out = Command::new(blender_exe())
        .args([
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
        ])
        .args([
            "--python-expr",
            "import os,sys;sys.path.insert(0,os.environ['BMCP_ADDON_PARENT']);import bmcp;\
             bmcp.register();assert bmcp._server is None,'server started';bmcp.unregister()",
        ])
        .env("BMCP_ADDON_PARENT", addon_parent())
        .env("BMCP_HOME", &home.dir)
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    assert!(session::list(&home.sessions()).is_empty());
}

#[test]
#[ignore = "needs BLENDER_EXE"]
fn addon_ops_inside_blender() {
    let out = Command::new(blender_exe())
        .args([
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
        ])
        .arg("--python")
        .arg(addon_parent().join("tests_bpy").join("run.py"))
        .env("BMCP_HOME", std::env::temp_dir().join("bmcp-it-bpy"))
        .output()
        .unwrap();
    let err = String::from_utf8_lossy(&out.stderr);
    assert!(out.status.success(), "{err}");
    eprintln!(
        "{}",
        err.lines().find(|l| l.starts_with("Ran ")).unwrap_or("")
    );
}

/// T4: the reference scenario from a cold session, help included; bytes of tool I/O (the
/// `arguments` sent and the text received), image excluded.
#[test]
#[ignore = "needs BLENDER_EXE"]
fn reference_scenario_bytes() {
    let mut home = Home::new("t4");
    home.spawn();
    write_png(&home.dir.join("work").join("wood.png"));
    let steps = [
        ("help", json!({})),
        ("help", json!({"op": "add"})),
        ("help", json!({"op": "mat"})),
        ("help", json!({"op": "tex"})),
        ("help", json!({"op": "xf"})),
        ("help", json!({"op": "render"})),
        (
            "ops",
            json!({"ops": [
            ["add", {"type": "cube", "name": "Box"}],
            ["add", {"type": "uv_sphere", "name": "Ball", "loc": [2, 0, 1]}],
            ["add", {"type": "plane", "name": "Floor", "size": 10}],
            ["mat", {"name": "Red", "color": [0.8, 0.1, 0.1], "on": "Box"}],
            ["mat", {"name": "Blue", "color": [0.1, 0.2, 0.8], "rough": 0.3, "on": "Ball"}],
            ["mat", {"name": "Grey", "color": [0.5, 0.5, 0.5], "on": "Floor"}],
            ["tex", {"mat": "Grey", "path": "wood.png"}]]}),
        ),
        (
            "ops",
            json!({"ops": [["xf", {"name": "Ball", "loc": [0, 2, 1]}]]}),
        ),
        ("scene", json!({"fields": "loc,mats", "filter": "MESH"})),
        (
            "ops",
            json!({"ops": [["render", {"path": "t4.png", "res": [320, 180],
            "engine": "BLENDER_WORKBENCH"}]]}),
        ),
    ];
    let requests: Vec<Value> = steps
        .iter()
        .enumerate()
        .map(|(i, (name, args))| {
            json!({"jsonrpc":"2.0","id":i,"method":"tools/call",
                "params":{"name":name,"arguments":args}})
        })
        .collect();
    let replies = mcp_session(&home, &[], &requests);
    let mut total = 0;
    for ((name, args), reply) in steps.iter().zip(&replies) {
        let text = reply["result"]["content"][0]["text"].as_str().unwrap_or("");
        assert_ne!(reply["result"]["isError"], true, "{name}: {text}");
        let bytes = args.to_string().len() + text.len();
        eprintln!("{name}: {bytes} bytes\n{text}");
        total += bytes;
    }
    eprintln!("T4 total tool I/O: {total} bytes");
    assert!(home.dir.join("work").join("t4.png").is_file());
    assert!(total <= 3000, "T4 {total} bytes");
}

/// `bmcp headless` loads only `bmcp/` from `<bmcp home>/addon`: a module planted beside it is
/// never imported (the folder is not on `sys.path`), and stray files inside `bmcp/` are removed.
#[test]
#[ignore = "needs Blender: set BLENDER_EXE"]
fn headless_imports_nothing_planted_beside_the_add_on() {
    let mut home = Home::new("planted");
    let addon = home.dir.join("addon");
    std::fs::create_dir_all(addon.join("bmcp")).unwrap();
    let marker = home.dir.join("planted-ran");
    let plant = format!(
        "open({:?}, 'w').write('x')\n",
        marker.to_string_lossy().replace('\\', "/")
    );
    // difflib: imported by the add-on after it is loaded (json and the like are loaded earlier).
    for name in ["difflib.py", "sitecustomize.py", "bmcp.py"] {
        std::fs::write(addon.join(name), &plant).unwrap();
    }
    std::fs::write(addon.join("bmcp").join("stray.py"), &plant).unwrap();
    let (_pid, session) = home.spawn_bmcp("off");
    assert!(Client::connect(&session).is_ok());
    assert!(!marker.exists(), "a planted module ran");
    assert!(!addon.join("bmcp").join("stray.py").exists());
}

/// A .blend saved by a headless Blender never carries the py log mirror (`serve_blocking` sets
/// the save handlers, not only the GUI).
#[test]
#[ignore = "needs Blender: set BLENDER_EXE"]
fn headless_save_keeps_the_py_log_out() {
    let mut home = Home::new("logsave");
    let (_pid, session) = home.spawn_bmcp("on");
    let mut c = Client::connect(&session).unwrap();
    let mirrored = c.call("py", json!({"code": "result = 'bmcp-py-log' in D.texts"}));
    assert_eq!(mirrored.unwrap(), true); // the session has a mirror that could leak
    // A copy: the open file stays unsaved, so it can be read back whatever the temp path.
    c.call(
        "batch",
        json!({"ops": [["save", {"path": "t.blend", "copy": true}]]}),
    )
    .unwrap();
    let saved = c
        .call(
            "py",
            json!({"code": "import os\np = os.path.join(os.environ['BMCP_HOME'], 'work', 't.blend')\n\
                with bpy.data.libraries.load(p) as (src, _):\n    result = sorted(src.texts)"}),
        )
        .unwrap();
    assert_eq!(saved, json!([]), "texts in the saved file: {saved}");
}

/// A 1x1 wood-brown PNG, enough for an image texture.
fn write_png(path: &Path) {
    const PNG: [u8; 69] = [
        137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13, 73, 72, 68, 82, 0, 0, 0, 1, 0, 0, 0, 1, 8, 2,
        0, 0, 0, 144, 119, 83, 222, 0, 0, 0, 12, 73, 68, 65, 84, 120, 156, 99, 232, 138, 209, 3, 0,
        2, 136, 1, 21, 120, 251, 90, 66, 0, 0, 0, 0, 73, 69, 78, 68, 174, 66, 96, 130,
    ];
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    std::fs::write(path, PNG).unwrap();
}

/// A headless Blender started by `bmcp headless` stops when that bmcp dies, even killed.
#[test]
#[ignore = "needs Blender: set BLENDER_EXE"]
fn headless_blender_dies_with_bmcp() {
    let mut home = Home::new("lifetime");
    let (bmcp_pid, session) = home.spawn_bmcp("off");
    assert!(Client::connect(&session).is_ok());
    home.kill(bmcp_pid);
    let deadline = Instant::now() + Duration::from_secs(15);
    while home
        .sessions()
        .join(format!("{}.json", session.pid))
        .exists()
    {
        assert!(Instant::now() < deadline, "Blender outlived bmcp");
        std::thread::sleep(Duration::from_millis(200));
    }
    assert!(Client::connect(&session).is_err(), "Blender still serving");
}

/// `bmcp install` into a throwaway Blender profile, then `bmcp doctor` against it.
#[test]
#[ignore = "needs BLENDER_EXE"]
fn install_then_doctor_in_a_temp_profile() {
    let mut home = Home::new("install");
    let dir = home.dir.clone();
    let profile = dir.join("profile");
    std::fs::create_dir(&profile).unwrap();
    let run = |cmd: &str| {
        let out = Command::new(env!("CARGO_BIN_EXE_bmcp"))
            .arg(cmd)
            .env("BMCP_HOME", &dir)
            .env("BLENDER_USER_RESOURCES", &profile)
            .env("BLENDER_EXE", blender_exe())
            .env("USERPROFILE", &dir) // ~/.claude.json of this test only
            .env("HOME", &dir)
            .current_dir(&dir)
            .output()
            .unwrap();
        let text = String::from_utf8_lossy(&out.stdout).into_owned();
        eprintln!(
            "bmcp {cmd}:\n{text}{}",
            String::from_utf8_lossy(&out.stderr)
        );
        (out.status.success(), text)
    };
    let (ok, text) = run("install");
    assert!(ok && text.contains("ok   install") && text.contains("claude mcp add"));
    let installed = profile.join("extensions/user_default/bmcp/__init__.py");
    assert!(installed.is_file(), "not in the temp profile");

    home.spawn();
    let dead = home.spawn();
    home.kill(dead.pid); // its session file stays behind
    let (ok, text) = run("doctor");
    assert!(!ok, "not registered yet: doctor must fail");
    assert!(
        text.contains("2 file(s), 1 live, 1 stale removed"),
        "{text}"
    );
    assert!(!dead.path.exists());
    let fails: Vec<&str> = text.lines().filter(|l| l.starts_with("FAIL")).collect();
    assert!(
        fails.len() == 1 && fails[0].contains("Claude Code"),
        "{text}"
    );
    assert!(text.contains("ok   extension") && text.contains("ok   ping"));
    assert!(text.lines().all(|l| l.chars().count() <= 100));

    let claude = r#"{"mcpServers":{"bmcp":{"command":"bmcp","args":["mcp"]}}}"#;
    std::fs::write(dir.join(".claude.json"), claude).unwrap();
    let (ok, text) = run("doctor");
    assert!(ok && text.contains("(user scope)"), "{text}");
}

/// The `--compat` names reach the right ops; `get_object_info` names one object even when
/// the name spells a type (`Camera`).
#[test]
#[ignore = "needs BLENDER_EXE"]
fn compat_tools_against_real_blender() {
    let mut home = Home::new("compat");
    home.spawn();
    let call = |id: u32, name: &str, args: Value| {
        json!({"jsonrpc":"2.0","id":id,"method":"tools/call",
            "params":{"name":name,"arguments":args}})
    };
    let setup = json!({"ops": [
        ["add", {"type": "camera", "name": "Cam2"}],
        ["prop", {"on": "@render", "path": "engine", "value": "BLENDER_WORKBENCH"}],
        ["prop", {"on": "@render", "path": "resolution_x", "value": 160}],
        ["prop", {"on": "@render", "path": "resolution_y", "value": 90}]]});
    let replies = mcp_session(
        &home,
        &["--compat"],
        &[
            json!({"jsonrpc":"2.0","id":0,"method":"tools/list"}),
            call(1, "ops", setup),
            call(2, "get_object_info", json!({"name": "Camera"})),
            call(3, "get_objects_summary", json!({})),
            call(4, "get_scene_info", json!({})),
            call(5, "get_viewport_screenshot", json!({"max_size": 128})),
            call(6, "render_thumbnail_to_path", json!({"path": "thumb.png"})),
            call(7, "execute_blender_code", json!({"code": "result = 1"})),
        ],
    );
    let text = |i: usize| replies[i]["result"]["content"][0]["text"].as_str().unwrap();
    for (i, r) in replies.iter().enumerate().skip(1) {
        eprintln!("reply {i} ({} bytes): {}", r.to_string().len(), text(i));
        assert!(i == 7 || r["result"]["isError"] != true, "{}", text(i));
    }
    assert_eq!(replies[0]["result"]["tools"].as_array().unwrap().len(), 12);
    let rows: Vec<&str> = text(2).lines().skip(2).collect(); // after header and columns
    assert!(
        rows.len() == 1 && rows[0].starts_with("Camera"),
        "{}",
        text(2)
    );
    assert!(text(3).contains("Cam2") && text(3).contains("Cube"));
    assert_eq!(replies[5]["result"]["content"][1]["type"], "image");
    assert!(home.dir.join("work").join("thumb.png").is_file());
    // py is off in a headless Blender started without --py on.
    assert_eq!(replies[7]["result"]["isError"], true);
    assert!(text(7).contains("py is off"), "{}", text(7));
}

/// `bmcp headless --py on`: py and its compat name run code and answer `result`.
#[test]
#[ignore = "needs BLENDER_EXE"]
fn py_on_through_mcp() {
    let mut home = Home::new("pyon");
    home.spawn_bmcp("on");
    let call = |id: u32, name: &str, code: &str| {
        json!({"jsonrpc":"2.0","id":id,"method":"tools/call",
            "params":{"name":name,"arguments":{"code":code}}})
    };
    let replies = mcp_session(
        &home,
        &["--compat"],
        &[
            call(1, "py", "result = {'n': len(D.objects)}"),
            call(
                2,
                "execute_blender_code",
                "bpy.ops.mesh.primitive_monkey_add()\nresult = len(D.objects)",
            ),
            call(3, "py", "print('hi')\nraise ValueError('boom')"),
        ],
    );
    let text = |i: usize| replies[i]["result"]["content"][0]["text"].as_str().unwrap();
    for (i, r) in replies.iter().enumerate() {
        eprintln!("reply {i}: {} bytes: {}", r.to_string().len(), text(i));
    }
    assert_eq!(text(0), r#"{"n":3}"#);
    assert_eq!(text(1).trim(), "4");
    assert_eq!(replies[2]["result"]["isError"], true);
    assert_eq!(text(2), "line 2: ValueError: boom | stdout …'hi'");
}

/// Killed while Blender runs a long py call: Blender still ends within its grace period.
#[test]
#[ignore = "needs BLENDER_EXE"]
fn headless_blender_dies_with_bmcp_even_mid_call() {
    let mut home = Home::new("midcall");
    let (bmcp_pid, session) = home.spawn_bmcp("on");
    let mut sleeper = Command::new(env!("CARGO_BIN_EXE_bmcp"))
        .args(["py", r#"{"code":"import time\ntime.sleep(60)"}"#])
        .env("BMCP_HOME", &home.dir)
        .env_remove("BMCP_PID")
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    std::thread::sleep(Duration::from_secs(2)); // the call is running in Blender
    home.kill(bmcp_pid);
    let deadline = Instant::now() + Duration::from_secs(15);
    while home
        .sessions()
        .join(format!("{}.json", session.pid))
        .exists()
    {
        assert!(
            Instant::now() < deadline,
            "Blender outlived bmcp during a call"
        );
        std::thread::sleep(Duration::from_millis(200));
    }
    assert!(Client::connect(&session).is_err(), "Blender still serving");
    let _ = sleeper.kill();
    let _ = sleeper.wait();
}
