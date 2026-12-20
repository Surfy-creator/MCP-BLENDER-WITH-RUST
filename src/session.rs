//! Session files written by the add-on: one `<pid>.json` per Blender process, holding the
//! loopback port and the 32-byte key (mirror: `addon/bmcp/__init__.py::session_dir`).

use crate::proto::KEY_LEN;
use serde_json::Value;
use std::path::{Path, PathBuf};
use std::{env, fs};

#[derive(Clone)]
pub struct Session {
    pub pid: u32,
    pub port: u16,
    pub key: [u8; KEY_LEN],
    pub path: PathBuf,
}

impl std::fmt::Debug for Session {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Session")
            .field("pid", &self.pid)
            .field("port", &self.port)
            .field("key", &"<redacted>")
            .finish()
    }
}

/// `$BMCP_HOME/sessions`, else `%LOCALAPPDATA%\bmcp\sessions`, else `~/.local/state/bmcp/sessions`.
pub fn dir() -> PathBuf {
    let home = env::var_os("BMCP_HOME")
        .map(PathBuf::from)
        .or_else(|| env::var_os("LOCALAPPDATA").map(|d| Path::new(&d).join("bmcp")))
        .or_else(|| env::var_os("HOME").map(|h| Path::new(&h).join(".local/state/bmcp")))
        .unwrap_or_else(|| PathBuf::from("bmcp"));
    home.join("sessions")
}

/// Sessions in `dir`, newest first. Files that do not parse are skipped (a Blender still
/// writing one replaces it atomically, so a bad file is never a live session).
pub fn list(dir: &Path) -> Vec<Session> {
    let Ok(entries) = fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut found: Vec<(std::time::SystemTime, Session)> = entries
        .flatten()
        .filter(|e| e.path().extension().is_some_and(|x| x == "json"))
        .filter_map(|e| {
            let modified = e.metadata().and_then(|m| m.modified()).ok()?;
            Some((modified, parse(&e.path())?))
        })
        .collect();
    found.sort_by_key(|(modified, _)| std::cmp::Reverse(*modified));
    found.into_iter().map(|(_, s)| s).collect()
}

fn parse(path: &Path) -> Option<Session> {
    let v: Value = serde_json::from_slice(&fs::read(path).ok()?).ok()?;
    Some(Session {
        pid: u32::try_from(v["pid"].as_u64()?).ok()?,
        port: u16::try_from(v["port"].as_u64()?).ok()?,
        key: decode_key(v["key"].as_str()?)?,
        path: path.to_path_buf(),
    })
}

fn decode_key(hex: &str) -> Option<[u8; KEY_LEN]> {
    if hex.len() != KEY_LEN * 2 || !hex.is_ascii() {
        return None;
    }
    let mut key = [0u8; KEY_LEN];
    for (i, byte) in key.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&hex[2 * i..2 * i + 2], 16).ok()?;
    }
    Some(key)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_valid_and_skips_invalid() {
        let d = env::temp_dir().join(format!("bmcp-session-test-{}", std::process::id()));
        fs::create_dir(&d).unwrap();
        let key = "ab".repeat(KEY_LEN);
        fs::write(
            d.join("42.json"),
            format!(r#"{{"pid":42,"port":5000,"key":"{key}"}}"#),
        )
        .unwrap();
        fs::write(d.join("43.json"), r#"{"pid":43,"port":70000,"key":"00"}"#).unwrap();
        fs::write(d.join("notes.txt"), "x").unwrap();
        let s = list(&d);
        fs::remove_dir_all(&d).unwrap();
        assert_eq!(s.len(), 1);
        assert_eq!((s[0].pid, s[0].port, s[0].key[0]), (42, 5000, 0xab));
    }

    #[test]
    fn debug_hides_the_key() {
        let s = Session {
            pid: 1,
            port: 2,
            key: [0xab; KEY_LEN],
            path: "x".into(),
        };
        let shown = format!("{s:?}");
        assert!(
            !shown.contains("171") && shown.contains("redacted"),
            "{shown}"
        );
    }

    #[test]
    fn key_must_be_64_hex_chars() {
        assert!(decode_key(&"0".repeat(63)).is_none());
        assert!(decode_key(&"zz".repeat(KEY_LEN)).is_none());
        assert!(decode_key(&"é".repeat(KEY_LEN)).is_none());
    }
}
