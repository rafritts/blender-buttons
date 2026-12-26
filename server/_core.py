"""TCP bridge + FastMCP instance + compact receipt formatting for Blender Buttons."""

import json
import socket
import threading

from mcp.server.fastmcp import FastMCP

from server._instructions import INSTRUCTIONS

ADDON_HOST = "localhost"
PORT_MIN = 8765
PORT_MAX = 8785  # exclusive
PORT_RANGE = range(PORT_MIN, PORT_MAX)

_attached_port = None
_resolve_lock = threading.RLock()

mcp = FastMCP("blender-buttons", instructions=INSTRUCTIONS)


def _ping(port: int, timeout: float = 0.4) -> dict | None:
    try:
        with socket.create_connection((ADDON_HOST, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall((json.dumps({"tool": "ping", "params": {}}) + "\n").encode())
            data = b""
            while b"\n" not in data:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
        r = json.loads(data.decode().strip())
    except (ConnectionRefusedError, socket.timeout, OSError, ValueError):
        return None
    if isinstance(r, dict) and r.get("ok_ping"):
        r["port"] = port
        return r
    return None


def discover_instances(timeout: float = 0.4) -> list:
    return [i for i in (_ping(p, timeout) for p in PORT_RANGE) if i]


def attached_port():
    return _attached_port


def set_attached(port):
    global _attached_port
    _attached_port = int(port) if port is not None else None


def _describe(i: dict) -> str:
    name = i.get("label") or i.get("blend_file") or "(unsaved)"
    ver = i.get("version", "1.x")
    busy_s = ""
    if i.get("busy") and isinstance(i.get("active_job"), dict):
        aj = i["active_job"]
        lbl = f" '{aj['label']}'" if aj.get("label") else ""
        busy_s = f"  [BUSY: {aj.get('tool')}{lbl} {aj.get('elapsed_s', '?')}s]"
    return (
        f"  • port {i['port']}: {name}  [addon {ver}, Blender {i.get('blender_version', '?')}, "
        f"{i.get('mesh_count', '?')} meshes, pid {i.get('pid', '?')}]{busy_s}"
    )


def _resolve_target():
    if _attached_port is not None:
        return _attached_port, None
    live = discover_instances()
    if not live:
        return None, {
            "error": (
                "No Blender instance is reachable. Open Blender with the 'Blender Buttons' "
                "extension enabled, or call `connect op=launch`."
            )
        }
    if len(live) == 1:
        set_attached(live[0]["port"])
        return _attached_port, None
    lines = "\n".join(_describe(i) for i in live)
    return None, {
        "error": (
            "Multiple Blender instances are running — call `connect op=attach port=<N>`:\n"
            f"{lines}"
        )
    }


def _unreachable_error(port, exc) -> dict:
    return {
        "error": (
            f"Cannot reach Blender extension on {ADDON_HOST}:{port} ({type(exc).__name__}). "
            "Run `connect op=list` or `connect op=launch`."
        )
    }


def _send_recv(port: int, payload: str, timeout: float):
    sock = socket.create_connection((ADDON_HOST, port), timeout=timeout)
    with sock:
        sock.settimeout(timeout)
        sock.sendall(payload.encode())
        data = b""
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
            if b"\n" in data:
                break
    return json.loads(data.decode().strip())


def call_blender(tool: str, params: dict = None, label: str = "", timeout: float = 60,
                 port: int = None) -> dict:
    explicit_port = port is not None
    if not explicit_port:
        with _resolve_lock:
            port, err = _resolve_target()
        if err:
            return err
    payload = json.dumps({
        "tool": tool,
        "params": params or {},
        "label": label,
        "timeout": timeout,
    }) + "\n"
    try:
        return _send_recv(port, payload, timeout)
    except ConnectionRefusedError as e:
        if explicit_port:
            return _unreachable_error(port, e)
        with _resolve_lock:
            set_attached(None)
            port, err = _resolve_target()
        if err:
            return err
        try:
            return _send_recv(port, payload, timeout)
        except (ConnectionRefusedError, socket.timeout, OSError) as e2:
            return _unreachable_error(port, e2)
    except (socket.timeout, OSError) as e:
        return _unreachable_error(port, e)


def fmt_status(result: dict) -> str:
    s = result.get("blender_status")
    if not s:
        return ""
    wb = s.get("world_bounds") or {}
    r = s.get("render") or {}
    lines = [
        "",
        "── status ────────────────────────────────────",
        f"  active:   {s.get('active_object')} ({s.get('active_type')})  mode={s.get('mode')}",
        f"  objects:  {s.get('object_count')} ({s.get('mesh_count')} meshes)  history={s.get('history_depth')}",
    ]
    if s.get("dimensions"):
        lines.append(
            f"  dims:     {s.get('dimensions')} ({s.get('dims_basis', 'world')})  "
            f"z={wb.get('z')}"
        )
    if s.get("modifiers"):
        mods = " · ".join(
            f"{m['type']} '{m['name']}'" + ("" if m.get("show_viewport") else "(off)")
            for m in s["modifiers"]
        )
        lines.append(f"  mods:     {mods}")
    if r:
        lines.append(
            f"  render:   {r.get('engine')}  {r.get('view_transform')} / {r.get('look')}  exp={r.get('exposure')}"
        )
    if s.get("world_locked"):
        lines.append("  ⚠ world_locked: True (call `history op=acknowledge` after inspecting)")
    lines.append("──────────────────────────────────────────────")
    return "\n".join(lines)
