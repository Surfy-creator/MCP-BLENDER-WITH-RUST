# SPDX-License-Identifier: GPL-3.0-or-later
"""Loopback server: authenticates each client, then hands its requests to Blender's main
thread through a queue (at most MAX_CLIENTS calls in flight). No bpy here: the executor is
injected, so this module is tested outside Blender."""

import collections
import json
import os
import queue
import secrets
import select
import socket
import threading
import time

from . import wire

HANDSHAKE_TIMEOUT = 1.0  # whole handshake; a real client needs a few milliseconds
IDLE_TIMEOUT = 900.0  # authenticated connection with no request; the client reconnects
CALL_TIMEOUT = 300.0  # the Rust client waits a little longer than this
MAX_PENDING = 32  # connections in their handshake; when full, the oldest is dropped
MAX_CLIENTS = 8  # authenticated connections
MAX_ERROR = 200  # bytes
WATCH_INTERVAL = 0.2  # seconds between checks that the waiting client is still there


def one_line(text):
    """Client-facing error text: a single line of at most MAX_ERROR bytes of UTF-8."""
    flat = " ".join(str(text).split())
    return flat.encode()[:MAX_ERROR].decode(errors="ignore")


class BatchError(Exception):
    """A failed ops batch: its message already names the op and the cause."""


def short_error(e):
    msg = e.args[0] if len(e.args) == 1 and isinstance(e.args[0], str) else str(e)
    if isinstance(e, BatchError):
        return one_line(msg)  # already names the op and the cause
    return one_line(f"{type(e).__name__}: {msg}")


def _timed_out(call):
    if call.cancel():
        return "timeout: cancelled before Blender ran it (modal dialog open?)"
    if call.state == "resumed":
        return "timeout: approved in Blender in time; it ran or is still running, its result is lost"
    if call.deferred:
        return "timeout: no answer in Blender's dialog; nothing ran, and a late Run is ignored"
    return "timeout: still running in Blender; its result is lost"


def _peer_closed(conn):
    """True once the client has closed its end (EOF waiting) or the socket is dead."""
    try:
        readable, _, _ = select.select([conn], [], [], 0)
        return bool(readable) and conn.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


def write_session(directory, port, key):
    """Writes `<pid>.json` atomically. Its secrecy relies on the folder's ACL: the default
    folder, under the user profile, is readable by the user (and admins/SYSTEM) only."""
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"{os.getpid()}.json")
    tmp = os.path.join(directory, f"{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"pid": os.getpid(), "port": port, "key": key.hex()}, f)
    os.replace(tmp, path)
    return path


def listen_loopback():
    """127.0.0.1 on an ephemeral port; on Windows no other socket may bind the same port."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    s.bind(("127.0.0.1", 0))
    s.listen()
    return s


def _shutdown(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)  # wakes the thread blocked on it
    except OSError:
        pass


def _reject_constant(name):
    raise ValueError(f"{name} is not valid JSON")


def parse_request(raw):
    """(id, op, args) of a request frame; raises ValueError/TypeError/KeyError/RecursionError."""
    req = json.loads(raw, parse_constant=_reject_constant)
    rid, op, args = req["id"], req["op"], req.get("args", {})
    if type(rid) is not int or not isinstance(op, str) or not isinstance(args, dict):
        raise TypeError("id must be an integer, op a string and args an object")
    return rid, op, args


class Call:
    """One queued request. `state` moves queued → running → done, or queued → cancelled."""

    def __init__(self, op, args):
        self.op, self.args, self.reply = op, args, {}
        self.state, self.deferred = "queued", False
        self.lock = threading.Lock()
        self.done = threading.Event()

    def start(self):
        with self.lock:
            if self.state != "queued":
                return False
            self.state = "running"
            return True

    def cancel(self):
        """True if the call had not started: it will never run. A running call is abandoned:
        a deferred one (py waiting for the user) can then never resume."""
        with self.lock:
            if self.state == "queued":
                self.state = "cancelled"
                return True
            if self.state == "running":
                self.state = "abandoned"
            return False

    def resume(self):
        """For a deferred call: True if its client still waits; the call is then past cancel."""
        with self.lock:
            if self.state != "running":
                return False
            self.state = "resumed"
            return True

    def finish(self, ok=None, err=None):
        self.reply = {"err": err} if err is not None else {"ok": ok}
        self.done.set()


class Deferred:
    """An op result meaning "answered later": `begin(call)` keeps the call and, on the main
    thread, ends it with `call.resume()` then `call.finish()` (or `finish(err=…)` if refused)."""

    def __init__(self, begin):
        self.begin = begin


class Server:
    def __init__(self, execute, session_dir, call_timeout=CALL_TIMEOUT):
        self._execute = execute  # (op, args) -> JSON-able result; called on the main thread only
        self._call_timeout = call_timeout
        self._queue = queue.Queue()
        self._lock = threading.Lock()
        self._pending = collections.deque()  # sockets in their handshake, oldest first
        self._clients = set()  # authenticated sockets
        self._stop = threading.Event()
        self.executed = 0
        self.key = secrets.token_bytes(32)
        self._sock = listen_loopback()
        self.port = self._sock.getsockname()[1]
        self.session_path = write_session(session_dir, self.port, self.key)
        threading.Thread(target=self._accept, name="bmcp-accept", daemon=True).start()

    # -- socket threads -------------------------------------------------------------------
    def _accept(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            # Never refuse: a flood would then lock real clients out. Evicting the oldest
            # pending peer bounds threads to about accept rate x HANDSHAKE_TIMEOUT.
            with self._lock:
                if len(self._pending) >= MAX_PENDING:
                    _shutdown(self._pending.popleft())
                self._pending.append(conn)
            try:
                threading.Thread(target=self._serve, args=(conn,), name="bmcp-client", daemon=True).start()
            except RuntimeError:  # no thread available: drop this connection, keep accepting
                with self._lock:
                    if conn in self._pending:
                        self._pending.remove(conn)
                conn.close()

    def _serve(self, conn):
        with conn:
            if self._authenticate(conn) and self._admit(conn):
                try:
                    self._loop(conn)
                finally:
                    with self._lock:
                        self._clients.discard(conn)

    def _authenticate(self, conn):
        try:
            wire.server_handshake(conn, self.key, time.monotonic() + HANDSHAKE_TIMEOUT)
            return True
        except (OSError, wire.ProtocolError):
            return False  # unauthenticated: dropped, nothing ran
        finally:
            with self._lock:
                if conn in self._pending:
                    self._pending.remove(conn)

    def _admit(self, conn):
        with self._lock:
            if len(self._clients) < MAX_CLIENTS and not self._stop.is_set():
                self._clients.add(conn)
                return True
        try:
            wire.write_frame(conn, _reply(None, err="too many clients connected to this Blender"))
        except OSError:
            pass
        return False

    def _loop(self, conn):
        conn.settimeout(IDLE_TIMEOUT)
        try:
            while not self._stop.is_set():
                wire.write_frame(conn, self._submit(wire.read_frame(conn), conn))
        except (OSError, wire.ProtocolError):
            pass  # oversized frame, idle timeout or closed connection

    def _submit(self, raw, conn=None):
        try:
            rid, op, args = parse_request(raw)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
            return _reply(None, err=one_line(f"bad request: {type(e).__name__}: {e}"))
        call = Call(op, args)
        self._queue.put(call)
        deadline = time.monotonic() + self._call_timeout
        while not call.done.wait(min(WATCH_INTERVAL, max(0.0, deadline - time.monotonic()))):
            if conn is not None and _peer_closed(conn):
                call.cancel()  # nobody waits for it any more: a later Run must not run it
                raise OSError("client closed the connection")
            if time.monotonic() >= deadline:
                return _reply(rid, err=_timed_out(call))
        return _reply(rid, **call.reply)

    # -- main thread ----------------------------------------------------------------------
    def _run(self, call):
        if not call.start():
            return  # cancelled while queued
        self.executed += 1
        try:
            result = self._execute(call.op, call.args)
        except Exception as e:  # noqa: BLE001 — op boundary: any error goes back to the client, Blender keeps running
            call.finish(err=short_error(e))
            return
        if isinstance(result, Deferred):
            call.deferred = True
            try:
                result.begin(call)  # answered later, on the main thread
            except Exception as e:  # noqa: BLE001 — same boundary: the client gets the error
                call.resume() and call.finish(err=short_error(e))
        else:
            call.finish(ok=result)

    def client_count(self):
        with self._lock:
            return len(self._clients)

    def drain(self, budget=0.02):
        """GUI timer callback body: runs queued calls for at most `budget` seconds."""
        end = time.monotonic() + budget
        while time.monotonic() < end:
            try:
                self._run(self._queue.get_nowait())
            except queue.Empty:
                return

    def serve_forever(self):
        """Headless: blocks the main thread, running calls as they arrive."""
        while not self._stop.is_set():
            try:
                self._run(self._queue.get(timeout=0.2))
            except queue.Empty:
                continue

    def request_stop(self):
        """Any thread: serve_forever() returns within its poll interval."""
        self._stop.set()

    def close(self):
        self._stop.set()
        self._sock.close()
        with self._lock:
            for conn in [*self._pending, *self._clients]:
                _shutdown(conn)
        try:
            os.remove(self.session_path)
        except OSError:
            pass


def _reply(rid, **fields):
    try:
        return json.dumps({"id": rid, **fields}, separators=(",", ":"), allow_nan=False).encode()
    except (TypeError, ValueError) as e:
        return json.dumps({"id": rid, "err": "result not serialisable: " + short_error(e)}).encode()
