//! Authenticated client to a running Blender: one request frame, one reply frame.

use crate::proto::{self, MAX_FRAME};
use crate::session::{self, Session};
use serde_json::{Value, json};
use std::io;
use std::net::{SocketAddr, TcpStream};
use std::path::Path;
use std::time::Duration;

/// Windows reports a closed loopback port as refused only after ~2.05 s (SYN retries,
/// measured): below that the error is `TimedOut` and a dead session could not be told apart.
const CONNECT_TIMEOUT: Duration = Duration::from_secs(3);
/// The add-on gives up on a call after 300 s and then answers; wait a little longer.
const CALL_TIMEOUT: Duration = Duration::from_secs(330);

pub struct Client {
    stream: TcpStream,
    next_id: u64,
    pub pid: u32,
}

impl Client {
    pub fn connect(s: &Session) -> io::Result<Self> {
        let addr = SocketAddr::from(([127, 0, 0, 1], s.port));
        let mut stream = TcpStream::connect_timeout(&addr, CONNECT_TIMEOUT)?;
        stream.set_nodelay(true)?;
        stream.set_read_timeout(Some(CONNECT_TIMEOUT))?;
        proto::client_handshake(&mut stream, &s.key)?;
        stream.set_read_timeout(Some(CALL_TIMEOUT))?;
        Ok(Self {
            stream,
            next_id: 1,
            pid: s.pid,
        })
    }

    /// Connects to the Blender named by `BMCP_PID`, else to the newest live session.
    pub fn connect_default() -> Result<Self, String> {
        Self::connect_in(&session::dir(), std::env::var("BMCP_PID").ok().as_deref())
    }

    /// Tries each session of `dir`, newest first; a session that fails is skipped. Its file
    /// is removed when that Blender is gone: the port refuses connections, or another
    /// program now holds it (it does not speak bmcp).
    pub fn connect_in(dir: &Path, pid: Option<&str>) -> Result<Self, String> {
        let mut errors = Vec::new();
        for s in session::list(dir) {
            if pid.is_some_and(|p| p != s.pid.to_string()) {
                continue;
            }
            match Self::connect(&s) {
                Ok(c) => return Ok(c),
                Err(e) if is_gone(&e) => {
                    let _ = std::fs::remove_file(&s.path);
                }
                Err(e) => errors.push(format!("pid {}: {e}", s.pid)),
            }
        }
        if errors.is_empty() {
            Err("no Blender running bmcp (enable the add-on, or run `bmcp headless`)".into())
        } else {
            Err(format!("no Blender answered ({})", errors.join("; ")))
        }
    }

    /// Runs one op; `Err` holds the add-on's one-line error or a transport error.
    pub fn call(&mut self, op: &str, args: Value) -> Result<Value, String> {
        let id = self.next_id;
        self.next_id += 1;
        let req = json!({"id": id, "op": op, "args": args}).to_string();
        proto::write_frame(&mut self.stream, req.as_bytes()).map_err(|e| e.to_string())?;
        let raw = proto::read_frame(&mut self.stream, MAX_FRAME).map_err(|e| e.to_string())?;
        let mut reply: Value = serde_json::from_slice(&raw).map_err(|e| e.to_string())?;
        // A reply without id is the add-on refusing the request or the connection.
        if reply["id"] != id && !reply["id"].is_null() {
            return Err("reply out of order".into());
        }
        match reply.get_mut("err").map(Value::take) {
            Some(Value::String(e)) => Err(e),
            Some(e) => Err(e.to_string()),
            None if reply["id"].is_null() => Err("reply without id".into()),
            None => Ok(reply.get_mut("ok").map(Value::take).unwrap_or(Value::Null)),
        }
    }
}

/// `InvalidData` comes from a hello that is not `bmcp1` (another program on the port). If the
/// protocol ever changes, bump the magic and accept both here before removing anything.
fn is_gone(e: &io::Error) -> bool {
    matches!(
        e.kind(),
        io::ErrorKind::ConnectionRefused | io::ErrorKind::InvalidData
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pid_filter_skips_other_sessions() {
        let d = std::env::temp_dir().join(format!("bmcp-bridge-test-{}", std::process::id()));
        std::fs::create_dir(&d).unwrap();
        let key = "00".repeat(proto::KEY_LEN);
        let f = d.join("42.json");
        std::fs::write(&f, format!(r#"{{"pid":42,"port":1,"key":"{key}"}}"#)).unwrap();
        let err = Client::connect_in(&d, Some("7")).err().unwrap();
        let kept = f.exists();
        std::fs::remove_dir_all(&d).unwrap();
        assert!(err.starts_with("no Blender running"), "{err}");
        assert!(kept, "a filtered-out session must not be touched");
    }
}
