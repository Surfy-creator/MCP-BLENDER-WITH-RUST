# SPDX-License-Identifier: GPL-3.0-or-later
"""bmcp Blender extension: serves authenticated bmcp clients on 127.0.0.1.

GUI: `register()` starts the server and a timer that runs calls on the main thread.
Headless (`blender --background`): `serve_blocking()`, because timers never run there."""

import os

from .server import Server

_server = None
STOP_GRACE = 5.0  # seconds a headless Blender gets to finish its call once bmcp is gone


def session_dir():
    """Mirror of src/session.rs::dir()."""
    home = os.environ.get("BMCP_HOME")
    if not home and os.environ.get("LOCALAPPDATA"):
        home = os.path.join(os.environ["LOCALAPPDATA"], "bmcp")
    if not home:
        home = os.path.join(os.path.expanduser("~"), ".local", "state", "bmcp")
    return os.path.join(home, "sessions")


def _execute(op, args):
    from . import ops  # imports bpy: only ever called on Blender's main thread

    return ops.run(op, args, _server)


def _start():
    global _server
    if _server is None:
        _server = Server(_execute, session_dir())


def _stop():
    global _server
    if _server is not None:
        _server.close()
        _server = None


def _tick():
    if _server is not None:
        _server.drain()
    return 0.02


def register():
    import bpy

    if bpy.app.background:
        return  # headless scripts serve only when they call serve_blocking() themselves
    from . import ui

    ui.register()
    _start()
    bpy.app.timers.register(_tick, persistent=True)


def unregister():
    import bpy

    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    _stop()
    if not bpy.app.background:
        from . import ui

        ui.unregister()


def serve_blocking():
    _start()
    if os.environ.get("BMCP_WATCH_STDIN") == "1":  # set by `bmcp headless`, which holds the pipe
        import sys
        import threading
        import time

        server = _server

        def watch():
            sys.stdin.buffer.read()  # returns at EOF: the bmcp that started us is gone
            server.request_stop()
            time.sleep(STOP_GRACE)  # still here: a call is running (maybe forever); end anyway
            server.close()
            os._exit(0)

        threading.Thread(target=watch, daemon=True).start()
    try:
        _server.serve_forever()
    finally:
        _stop()
