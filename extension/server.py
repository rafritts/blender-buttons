"""Dispatch + TCP socket server for Blender Buttons v2."""

import json
import queue as _queue
import socket
import threading
import time

from . import (
    files,
    handles,
    history,
    inspect_render,
    introspect,
    lod,
    quality,
    queries,
    runner,
    scene_ops,
    shapes,
    state,
    validation,
)

_TOOL_MODULES = (
    runner,
    validation,
    quality,
    introspect,
    queries,
    shapes,
    handles,
    lod,
    inspect_render,
    scene_ops,
    history,
    files,
)

TOOLS = {}
for _mod in _TOOL_MODULES:
    TOOLS.update(_mod.TOOLS)

LOCK_EXEMPT_TOOLS = (
    state.NON_UNDOABLE_TOOLS
    | {
        "acknowledge_mutation",
        "inspect_changes",
        "turnaround_sheet",
        "calibrate_assets",
        "render_to_file",
        "get_blender_status",
        "get_scene_tree",
        "get_selection",
        "vram_audit",
        "lod_open",
        "lod_zoom",
        "lod_up",
        "lod_read",
        "lod_profile",
        "lod_measure",
        "lod_loops",
        "lod_diagnose",
        "lod_status",
        "lod_reset",
        "lod_focus_sheet",
        "ping",
    }
)


def execute_command(command):
    tool = command.get("tool")
    params = command.get("params") or {}
    label = command.get("label", "")
    fn = TOOLS.get(tool)
    if fn is None:
        return {"error": f"Unknown tool: {tool}. Available: {sorted(TOOLS)}"}

    is_self_managed = tool in state.SELF_MANAGED_MUTATORS
    is_mutating = (tool not in state.NON_UNDOABLE_TOOLS) and not is_self_managed

    if is_mutating:
        state.ensure_undo_primed()

    try:
        result = fn(params)
    except Exception as e:
        result = {"error": f"{type(e).__name__}: {e}"}

    if is_mutating and isinstance(result, dict) and result.get("success"):
        try:
            op_id = state.log_operation(tool, params, label)
            result["op_id"] = op_id
            state.push_undo_step(f"{op_id}: {label or tool}")
        except Exception as e:
            result.setdefault("warning", f"post-op history/undo skipped: {type(e).__name__}: {e}")

    if tool not in state.NO_STATUS_TOOLS and isinstance(result, dict):
        try:
            focus = result.get("status_focus") if result.get("success") else None
            sp = {"focus": focus} if focus else {}
            result["blender_status"] = scene_ops.get_blender_status(sp).get("status")
        except Exception:
            pass
    return result


def handle_client(conn):
    try:
        data = b""
        while True:
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
            if b"\n" in data:
                break

        command = json.loads(data.decode().strip())
        tool_name = command.get("tool")

        # Fast-path off-thread heartbeat: if Blender's main thread is busy inside a
        # long USD import / Cycles render / script, answer `ping` immediately with
        # active job metadata instead of stalling behind the main-thread queue.
        if tool_name == "ping" and state._active_job is not None:
            job = state._active_job
            cached = dict(state._last_ping_cache)
            cached.update({
                "success": True,
                "ok_ping": True,
                "port": state.PORT,
                "busy": True,
                "active_job": {
                    "tool": job.get("tool"),
                    "label": job.get("label") or "",
                    "elapsed_s": round(time.time() - job.get("started_at", time.time()), 1),
                },
            })
            conn.sendall((json.dumps(cached, default=str) + "\n").encode())
            return

        result_event = threading.Event()
        result_box = [None]

        def on_main_thread():
            tool = command.get("tool")
            state._active_job = {
                "tool": tool,
                "label": command.get("label", ""),
                "started_at": time.time(),
            }
            try:
                state.detect_external_mutation()
                if state._world_locked and tool not in LOCK_EXEMPT_TOOLS:
                    result_box[0] = state.lock_error(tool)
                else:
                    res = execute_command(command)
                    if tool == "ping" and isinstance(res, dict) and res.get("ok_ping"):
                        res["busy"] = False
                        state._last_ping_cache = dict(res)
                    result_box[0] = res
            except Exception as e:
                result_box[0] = {"error": f"{type(e).__name__}: {e}"}
            finally:
                state._active_job = None
                result_event.set()
            return None

        timeout = command.get("timeout") or 60
        state._request_queue.put(on_main_thread)
        finished = result_event.wait(timeout=timeout)

        if not finished or result_box[0] is None:
            tool = command.get("tool")
            conn.sendall(
                (
                    json.dumps({
                        "error": (
                            f"'{tool}' timed out after {timeout}s. It may still be running "
                            "on Blender's main thread — do not blindly retry."
                            if not finished
                            else f"'{tool}' aborted unexpectedly on Blender's main thread."
                        )
                    }) + "\n"
                ).encode()
            )
        else:
            conn.sendall((json.dumps(result_box[0], default=str) + "\n").encode())
    except Exception as e:
        try:
            conn.sendall((json.dumps({"error": str(e)}) + "\n").encode())
        except Exception:
            pass
    finally:
        conn.close()


def bind_free_port():
    for p in range(state.PORT_MIN, state.PORT_MAX):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("localhost", p))
        except OSError:
            s.close()
            continue
        s.listen(5)
        s.settimeout(1.0)
        state.PORT = p
        return s
    return None


def server_loop(sock=None):
    if sock is None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("localhost", state.PORT))
        sock.listen(5)
        sock.settimeout(1.0)
    state._server_sock = sock
    try:
        while state._running:
            try:
                conn, _ = sock.accept()
                threading.Thread(target=handle_client, args=(conn,), daemon=True).start()
            except socket.timeout:
                continue
            except OSError:
                break
    finally:
        try:
            sock.close()
        except Exception:
            pass
        if state._server_sock is sock:
            state._server_sock = None


def process_queue():
    while not state._request_queue.empty():
        try:
            fn = state._request_queue.get_nowait()
        except _queue.Empty:
            break
        try:
            fn()
        except Exception as e:
            print(f"[blender_buttons] queued callback error: {type(e).__name__}: {e}")
    return 0.05
