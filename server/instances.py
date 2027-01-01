"""Instance discovery, attach/detach, and launch (auto-detects Flatpak Blender 5.x)."""

import os
import shutil
import subprocess
import time

from server import _core

SERVER_VERIFIED_BLENDER = "5.3"
_FLATPAK_ID = "org.blender.Blender"


def _ver_pair(version_str: str):
    try:
        parts = str(version_str).split(".")
        return int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
    except (ValueError, IndexError):
        return None


def _drift_note(version_str: str) -> str:
    if not version_str:
        return ""
    got, want = _ver_pair(version_str), _ver_pair(SERVER_VERIFIED_BLENDER)
    if got is None or want is None or got == want:
        return ""
    direction = "NEWER than" if got > want else "OLDER than"
    return f"\n⚠ version drift: Blender {version_str} is {direction} verified {SERVER_VERIFIED_BLENDER}."


def _name(i: dict) -> str:
    return i.get("label") or i.get("blend_file") or "(unsaved)"


def _line(i: dict, attached) -> str:
    mark = "  ← attached" if i["port"] == attached else ""
    return (
        f"  • port {i['port']}: {_name(i)}  "
        f"[addon {i.get('version', '1.x')}, Blender {i.get('blender_version', '?')}, "
        f"{i.get('mesh_count', '?')} meshes, mode {i.get('mode', '?')}, pid {i.get('pid', '?')}]{mark}"
    )


def _fmt(live: list, attached) -> str:
    if not live:
        return "No Blender instances reachable. Open Blender or call `connect op=launch`."
    lines = [f"Live Blender instances (verified against Blender {SERVER_VERIFIED_BLENDER}):"]
    lines.extend(_line(i, attached) for i in live)
    if attached is None:
        lines.append("(none attached — auto-attaches if one instance is live)")
    return "\n".join(lines)


def list_instances() -> str:
    return _fmt(_core.discover_instances(), _core.attached_port())


def current() -> str:
    a = _core.attached_port()
    if a is None:
        return "Not attached to any Blender instance. Call `connect op=list`."
    info = _core._ping(a)
    if info is None:
        _core.set_attached(None)
        return f"Port {a} is no longer reachable — detached."
    return (
        f"Attached to port {a}: {_name(info)} "
        f"[addon {info.get('version', '1.x')}, Blender {info.get('blender_version', '?')}, "
        f"{info.get('mesh_count', '?')} meshes]."
        + _drift_note(info.get("blender_version", ""))
    )


def _pick(matches: list, field: str, val: str):
    if not matches:
        return None, f"No live instance matching {field}='{val}'."
    if len(matches) > 1:
        ports = ", ".join(str(m["port"]) for m in matches)
        return None, f"{field}='{val}' matches multiple ports ({ports}) — pass port=."
    return matches[0], None


def attach(port=None, label="", file="") -> str:
    live = _core.discover_instances()
    if not live:
        return "No live instances. Open Blender or call `connect op=launch`."
    if port is not None:
        chosen = next((i for i in live if i["port"] == int(port)), None)
        if chosen is None:
            return f"No live instance on port {port}. Call `connect op=list`."
    elif label:
        chosen, err = _pick(
            [i for i in live if label.lower() in (i.get("label") or "").lower()],
            "label",
            label,
        )
        if err:
            return err
    elif file:
        chosen, err = _pick(
            [i for i in live if file.lower() in (i.get("blend_file") or "").lower()],
            "file",
            file,
        )
        if err:
            return err
    elif len(live) == 1:
        chosen = live[0]
    else:
        return "Multiple instances live — specify port=:\n" + _fmt(live, _core.attached_port())
    _core.set_attached(chosen["port"])
    return (
        f"Attached to port {chosen['port']}: {_name(chosen)} "
        f"[addon {chosen.get('version', '1.x')}, Blender {chosen.get('blender_version', '?')}]."
        + _drift_note(chosen.get("blender_version", ""))
    )


def detach() -> str:
    _core.set_attached(None)
    return "Detached from Blender instance."


def _detect_blender_cmd(blender: str = ""):
    if blender:
        return [blender]
    env = os.environ.get("BLENDER_BUTTONS_BLENDER")
    if env:
        return [env]
    path_bin = shutil.which("blender")
    if path_bin:
        return [path_bin]
    if shutil.which("flatpak"):
        chk = subprocess.run(
            ["flatpak", "info", _FLATPAK_ID],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if chk.returncode == 0:
            return ["flatpak", "run", _FLATPAK_ID]
    # WSL2 fallback: check Windows Blender Foundation install directories (newest first)
    win_root = "/mnt/c/Program Files/Blender Foundation"
    if os.path.isdir(win_root):
        cands = sorted(os.listdir(win_root), reverse=True)
        for entry in cands:
            exe = os.path.join(win_root, entry, "blender.exe")
            if os.path.isfile(exe):
                return [exe]
    return None


def launch(file="", blender="") -> str:
    cmd = _detect_blender_cmd(blender)
    if not cmd:
        return (
            "Cannot locate Blender executable (checked PATH and Flatpak org.blender.Blender). "
            "Set BLENDER_BUTTONS_BLENDER or pass blender=/path/to/blender."
        )
    before = {i["pid"] for i in _core.discover_instances()}
    args = list(cmd)
    if file:
        args.append(os.path.abspath(os.path.expanduser(file)))
    try:
        proc = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception as e:
        return f"Failed to launch Blender ({' '.join(args)}): {e}"

    deadline = 40.0
    waited = 0.0
    while waited < deadline:
        new = [i for i in _core.discover_instances() if i["pid"] not in before]
        match = next((i for i in new if i.get("pid") == proc.pid), None) or (new[0] if len(new) == 1 else None)
        if match:
            _core.set_attached(match["port"])
            return f"Launched Blender and attached to port {match['port']}: {_name(match)}."
        if proc.poll() is not None:
            return f"Blender exited during startup (code {proc.returncode})."
        time.sleep(1.0)
        waited += 1.0
    return (
        f"Launched Blender (pid {proc.pid}) but it did not register within {int(deadline)}s. "
        "Ensure 'Blender Buttons' extension is enabled; try `connect op=list`."
    )
