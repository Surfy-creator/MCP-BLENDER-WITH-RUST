//! Wire protocol between `bmcp` and the Blender add-on (mirror: `addon/bmcp/wire.py`).
//!
//! Frame: `u32` big-endian length, then the payload (at most [`MAX_FRAME`] bytes).
//! Handshake, before any command, every message a frame:
//!
//! ```text
//! server -> client   "bmcp1" ‖ Ns
//! client -> server   Nc ‖ HMAC(k, "bmcp1/client" ‖ Ns ‖ Nc)
//! server -> client   HMAC(k, "bmcp1/server" ‖ Nc ‖ Ns)
//! ```
//!
//! Each proof binds its role and both nonces, so a proof can be neither reflected nor replayed;
//! the key never crosses the socket.

use hmac::{Hmac, KeyInit, Mac};
use sha2::Sha256;
use std::io::{self, Read, Write};

pub const MAX_FRAME: usize = 16 << 20;
pub const KEY_LEN: usize = 32;
const NONCE_LEN: usize = 32;
const TAG_LEN: usize = 32;
const MAGIC: &[u8] = b"bmcp1";

pub fn write_frame(w: &mut impl Write, data: &[u8]) -> io::Result<()> {
    if data.len() > MAX_FRAME {
        return Err(invalid("frame too large"));
    }
    let mut buf = Vec::with_capacity(4 + data.len());
    buf.extend_from_slice(&(data.len() as u32).to_be_bytes());
    buf.extend_from_slice(data);
    w.write_all(&buf)?;
    w.flush()
}

pub fn read_frame(r: &mut impl Read, max: usize) -> io::Result<Vec<u8>> {
    let mut len = [0u8; 4];
    r.read_exact(&mut len)?;
    let len = u32::from_be_bytes(len) as usize;
    if len > max {
        return Err(invalid("frame too large"));
    }
    let mut buf = vec![0; len];
    r.read_exact(&mut buf)?;
    Ok(buf)
}

fn mac(key: &[u8], role: &[u8], first: &[u8], second: &[u8]) -> Hmac<Sha256> {
    let mut m = <Hmac<Sha256> as KeyInit>::new_from_slice(key).expect("HMAC takes any key size");
    for part in [b"bmcp1/".as_slice(), role, first, second] {
        m.update(part);
    }
    m
}

/// Client side of the handshake: proves knowledge of `key`, then checks the server's proof.
pub fn client_handshake(s: &mut (impl Read + Write), key: &[u8; KEY_LEN]) -> io::Result<()> {
    let hello = read_frame(s, MAGIC.len() + NONCE_LEN)?;
    let ns = hello
        .strip_prefix(MAGIC)
        .filter(|n| n.len() == NONCE_LEN)
        .ok_or_else(|| invalid("not a bmcp server"))?;
    let mut nc = [0u8; NONCE_LEN];
    getrandom::fill(&mut nc).map_err(|e| io::Error::other(e.to_string()))?;
    let tag = mac(key, b"client", ns, &nc).finalize().into_bytes();
    write_frame(s, &[&nc[..], &tag[..]].concat())?;
    let server_tag = read_frame(s, TAG_LEN).map_err(|_| denied("key refused by Blender"))?;
    mac(key, b"server", &nc, ns)
        .verify_slice(&server_tag)
        .map_err(|_| denied("server failed authentication"))
}

fn invalid(msg: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, msg)
}

fn denied(msg: &str) -> io::Error {
    io::Error::new(io::ErrorKind::PermissionDenied, msg)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::{TcpListener, TcpStream};
    use std::thread;

    const KEY: [u8; KEY_LEN] = [7; KEY_LEN];

    /// Test double of the add-on's server handshake; `role` lets a test forge the label.
    fn fake_server(
        key: [u8; KEY_LEN],
        proof_key: [u8; KEY_LEN],
        role: &'static [u8],
    ) -> (u16, thread::JoinHandle<bool>) {
        let l = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = l.local_addr().unwrap().port();
        let h = thread::spawn(move || {
            let (mut s, _) = l.accept().unwrap();
            let ns = [9u8; NONCE_LEN];
            write_frame(&mut s, &[MAGIC, &ns[..]].concat()).unwrap();
            let msg = read_frame(&mut s, NONCE_LEN + TAG_LEN).unwrap();
            let (nc, tag) = msg.split_at(NONCE_LEN);
            let ok = mac(&key, b"client", &ns, nc).verify_slice(tag).is_ok();
            if ok {
                let t = mac(&proof_key, role, nc, &ns).finalize().into_bytes();
                write_frame(&mut s, &t).unwrap();
            }
            ok
        });
        (port, h)
    }

    fn connect(port: u16) -> TcpStream {
        TcpStream::connect(("127.0.0.1", port)).unwrap()
    }

    #[test]
    fn frame_roundtrip_and_cap() {
        let mut buf = Vec::new();
        write_frame(&mut buf, b"hello").unwrap();
        assert_eq!(read_frame(&mut buf.as_slice(), 5).unwrap(), b"hello");
        assert!(read_frame(&mut buf.as_slice(), 4).is_err());
        let huge = u32::MAX.to_be_bytes();
        assert!(read_frame(&mut huge.as_slice(), MAX_FRAME).is_err());
    }

    #[test]
    fn handshake_succeeds_with_same_key() {
        let (port, h) = fake_server(KEY, KEY, b"server");
        client_handshake(&mut connect(port), &KEY).unwrap();
        assert!(h.join().unwrap());
    }

    #[test]
    fn wrong_key_is_refused_by_server() {
        let (port, h) = fake_server([1; KEY_LEN], [1; KEY_LEN], b"server");
        let err = client_handshake(&mut connect(port), &KEY).unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::PermissionDenied);
        assert!(!h.join().unwrap());
    }

    #[test]
    fn reflected_role_label_is_rejected_by_client() {
        // A server that answers with a client-labelled proof (a reflection) must not pass.
        let (port, h) = fake_server(KEY, KEY, b"client");
        let err = client_handshake(&mut connect(port), &KEY).unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::PermissionDenied);
        assert!(h.join().unwrap());
    }

    #[test]
    fn server_proof_under_another_key_is_rejected() {
        let (port, h) = fake_server(KEY, [1; KEY_LEN], b"server");
        let err = client_handshake(&mut connect(port), &KEY).unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::PermissionDenied);
        assert!(h.join().unwrap());
    }

    #[test]
    fn truncated_server_proof_is_rejected() {
        let l = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = l.local_addr().unwrap().port();
        let h = thread::spawn(move || {
            let (mut s, _) = l.accept().unwrap();
            let ns = [9u8; NONCE_LEN];
            write_frame(&mut s, &[MAGIC, &ns[..]].concat()).unwrap();
            let msg = read_frame(&mut s, NONCE_LEN + TAG_LEN).unwrap();
            let tag = mac(&KEY, b"server", &msg[..NONCE_LEN], &ns)
                .finalize()
                .into_bytes();
            write_frame(&mut s, &tag[..10]).unwrap();
        });
        let err = client_handshake(&mut connect(port), &KEY).unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::PermissionDenied);
        h.join().unwrap();
    }

    #[test]
    fn non_bmcp_server_is_rejected() {
        let l = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = l.local_addr().unwrap().port();
        let h = thread::spawn(move || {
            let (mut s, _) = l.accept().unwrap();
            write_frame(&mut s, b"HTTP/1.1 200 OK").unwrap();
        });
        assert!(client_handshake(&mut connect(port), &KEY).is_err());
        h.join().unwrap();
    }
}
