"""Structural correctness floor + persistent expect tripwires + quality gate.

Key v2 fixes over v1:
- Inverted normals checked ONLY on closed manifold meshes via exact signed volume
  (bm.calc_volume(signed=True) < -1e-9), eliminating false flags on open backdrops
  and non-convex toruses/bowls.
- Intended-clip tripwire (B20 fix) tests full-res BVH face overlap in addition to
  signed penetration depth (1000 samples), so declared clips never flicker VANISHED.
- Integrates anti-triangle-soup quality metrics from quality.py into validate receipts.
"""

import json

import bpy
import mathutils
from mathutils.bvhtree import BVHTree

from . import quality
from .common import (
    boundary_loop_count,
    eval_world_bmesh,
    euler_consistent,
    mesh_components,
    object_bvh,
    region_words,
    resolve_targets,
    scene_mesh_objects,
    surface_zmin,
    world_bbox,
)

_EPS = 1e-4
_CLIP_FLOOR_MM = 0.3
_AXES = "XYZ"

_INTENT_FREE = (
    "z_fight",
    "below_floor",
    "degenerate",
    "inverted_normals",
    "non_manifold",
    "self_intersection",
    "inconsistent_topology",
)
_CLIPPING = "clipping"
_OPEN_BOUNDARY = "open_boundary"
_SELF_INTERSECTION = "self_intersection"
_BELOW_FLOOR = "below_floor"
_DECLARABLE = frozenset((_CLIPPING, _OPEN_BOUNDARY, _SELF_INTERSECTION, _BELOW_FLOOR))
_SINGLE_PART_CHECKS = frozenset((_OPEN_BOUNDARY, _SELF_INTERSECTION, _BELOW_FLOOR))

_SCENE_KEY = "bb_intents"
_intents = []
_grounded = False


def _ensure_grounded():
    global _grounded
    if _grounded:
        return
    _grounded = True
    try:
        sc = bpy.context.scene
        raw = sc.get(_SCENE_KEY) if sc is not None else None
        if raw and not _intents:
            data = json.loads(raw)
            if isinstance(data, list):
                _intents.extend(data)
    except Exception:
        pass


def _persist_intents():
    try:
        sc = bpy.context.scene
        if sc is not None:
            sc[_SCENE_KEY] = json.dumps(_intents)
    except Exception:
        pass


def clear_intents():
    global _grounded
    _grounded = True
    _intents.clear()
    try:
        sc = bpy.context.scene
        raw = sc.get(_SCENE_KEY) if sc is not None else None
        if raw:
            data = json.loads(raw)
            if isinstance(data, list):
                _intents.extend(data)
    except Exception:
        pass


def _pair_key(check, a, b):
    return (check, frozenset((a, b)))


def _find_intent(check, a, b):
    key = _pair_key(check, a, b)
    for e in _intents:
        if _pair_key(e["check"], e["a"], e["b"]) == key:
            return e
    return None


def _token_matches(token, objname):
    if token == objname:
        return True
    coll = bpy.data.collections.get(token)
    if coll is not None:
        return objname in coll.all_objects
    return False


def _intent_for_pair(check, x, y):
    _ensure_grounded()
    for e in _intents:
        if e["check"] != check:
            continue
        if ((_token_matches(e["a"], x) and _token_matches(e["b"], y)) or
                (_token_matches(e["a"], y) and _token_matches(e["b"], x))):
            return e
    return None


def _single_intent(check, objname):
    _ensure_grounded()
    for e in _intents:
        if e["check"] == check and _token_matches(e["a"], objname):
            return e
    return None


def _prune_dead_intents():
    _ensure_grounded()
    changed = False
    for e in list(_intents):
        for tok in (e["a"], e["b"]):
            if bpy.data.objects.get(tok) is None and bpy.data.collections.get(tok) is None:
                _intents.remove(e)
                changed = True
                break
    if changed:
        _persist_intents()


def is_global_off():
    wm = bpy.context.window_manager
    return bool(getattr(wm, "bb_validate_off", False)) if wm else False


def mesh_excluded(name):
    obj = bpy.data.objects.get(name)
    if obj is None:
        return False
    if obj.get("bb_no_validate"):
        return True
    for coll in obj.users_collection:
        if coll.get("bb_no_validate"):
            return True
    return False


# ── Geometry detectors ────────────────────────────────────────────────────────

def _flat_panels(obj, eps_n=1e-3, eps_coord=1e-4):
    bm = eval_world_bmesh(obj)
    if bm is None:
        return []
    panels = {}
    for f in bm.faces:
        n = f.normal
        comps = (abs(n.x), abs(n.y), abs(n.z))
        axis = max(range(3), key=lambda i: comps[i])
        if comps[axis] < 1.0 - eps_n:
            continue
        if any(comps[i] > eps_n for i in range(3) if i != axis):
            continue
        others = [i for i in range(3) if i != axis]
        center = f.calc_center_median()
        coord = center[axis]
        sign = 1 if n[axis] >= 0 else -1
        us = [v.co[others[0]] for v in f.verts]
        vs = [v.co[others[1]] for v in f.verts]
        area = f.calc_area()
        key = (axis, sign, round(coord / max(eps_coord, 1e-9)))
        if key not in panels:
            panels[key] = [min(us), max(us), min(vs), max(vs), coord * area, area]
        else:
            p = panels[key]
            p[0] = min(p[0], min(us))
            p[1] = max(p[1], max(us))
            p[2] = min(p[2], min(vs))
            p[3] = max(p[3], max(vs))
            p[4] += coord * area
            p[5] += area
    bm.free()
    out = []
    for (axis, sign, bucket), p in panels.items():
        coord = p[4] / p[5] if p[5] > 1e-12 else bucket * eps_coord
        out.append({
            "obj": obj.name,
            "axis": axis,
            "sign": sign,
            "coord": coord,
            "u": (p[0], p[1]),
            "v": (p[2], p[3]),
        })
    return out


def _coplanar_pairs(objs, eps=_EPS):
    all_panels = [_flat_panels(o, eps_coord=eps) for o in objs]
    pairs = []
    for i in range(len(objs)):
        for j in range(i + 1, len(objs)):
            for a in all_panels[i]:
                for b in all_panels[j]:
                    if a["axis"] != b["axis"] or a["sign"] != b["sign"]:
                        continue
                    if abs(a["coord"] - b["coord"]) > eps:
                        continue
                    ou = min(a["u"][1], b["u"][1]) - max(a["u"][0], b["u"][0])
                    ov = min(a["v"][1], b["v"][1]) - max(a["v"][0], b["v"][0])
                    if ou > eps and ov > eps:
                        pairs.append({
                            "a": a["obj"],
                            "b": b["obj"],
                            "axis": _AXES[a["axis"]],
                            "coord": round(a["coord"], 4),
                            "overlap_mm": [round(ou * 1000, 1), round(ov * 1000, 1)],
                        })
    return pairs


def _self_intersections(bm, bvh):
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    face_vids = [set(v.index for v in f.verts) for f in bm.faces]
    count = 0
    for i, j in bvh.overlap(bvh):
        if i >= j:
            continue
        if face_vids[i] & face_vids[j]:
            continue
        count += 1
    return count


def _check_single_mesh(obj):
    bm = eval_world_bmesh(obj)
    if bm is None:
        return None
    try:
        boundary = 0
        non_manifold = 0
        for e in bm.edges:
            lf = len(e.link_faces)
            if lf == 1:
                boundary += 1
            elif lf != 2:
                non_manifold += 1
        zero_area = sum(1 for f in bm.faces if f.calc_area() < 1e-9)
        b_loops = boundary_loop_count(bm) if boundary else 0
        euler_ok, chi = euler_consistent(
            len(bm.verts), len(bm.edges), len(bm.faces), b_loops, mesh_components(bm)
        )
        # Signed-volume inverted-normal test ONLY on closed manifold meshes.
        inverted = False
        if boundary == 0 and non_manifold == 0 and len(bm.faces) >= 4:
            try:
                signed_vol = bm.calc_volume(signed=True)
                if signed_vol < -1e-9:
                    inverted = True
            except Exception:
                inverted = False

        bvh = BVHTree.FromBMesh(bm)
        self_x = _self_intersections(bm, bvh) if len(bm.faces) else 0
        return {
            "object": obj.name,
            "watertight": (non_manifold == 0 and boundary == 0),
            "non_manifold_edges": non_manifold,
            "boundary_edges": boundary,
            "boundary_loops": b_loops,
            "euler_ok": euler_ok,
            "euler_characteristic": chi,
            "inverted_normals": inverted,
            "zero_area_faces": zero_area,
            "self_intersections": self_x,
        }
    finally:
        bm.free()


def _bvh_pairs_overlap(a_obj, b_obj):
    """Exact full-res evaluated BVH face overlap check (fixes B20 tripwire flicker)."""
    ba = object_bvh(a_obj)
    bb = object_bvh(b_obj)
    if ba is None or bb is None:
        return False
    return bool(ba.overlap(bb))


def _true_penetration_mm(a_name, b_name, cap=1000):
    from . import introspect
    a = bpy.data.objects.get(a_name)
    b = bpy.data.objects.get(b_name)
    if a is None or b is None:
        return 0.0
    pa = introspect._prepare(a, cap=cap)
    pb = introspect._prepare(b, cap=cap)
    if pa is None or pb is None:
        return 0.0
    worst = 0.0
    for src, dst in ((pa, pb), (pb, pa)):
        for v in src["verts"]:
            sd = introspect._signed_distance(v, dst)
            if sd is not None and sd < 0.0 and -sd > worst:
                worst = -sd
    return round(worst * 1000, 1)


def _min_bbox_overlap_mm(a_name, b_name):
    from .common import world_bbox
    a = bpy.data.objects.get(a_name)
    b = bpy.data.objects.get(b_name)
    if a is None or b is None:
        return 0.0
    ax = world_bbox(a)
    bx = world_bbox(b)
    m = min((min(ax[i + 3], bx[i + 3]) - max(ax[i], bx[i])) for i in range(3))
    return round(m * 1000, 1) if m > 0 else 0.0


def _clip_region_hint(a_name, b_name):
    """Return a concise region word (e.g. 'top-right') on `a` where it overlaps `b`."""
    a_obj = bpy.data.objects.get(a_name)
    b_obj = bpy.data.objects.get(b_name)
    if a_obj is None or b_obj is None:
        return None
    ba = object_bvh(a_obj)
    bb = object_bvh(b_obj)
    if ba is None or bb is None:
        return None
    overlaps = ba.overlap(bb)
    if not overlaps:
        return None
    bm_a = eval_world_bmesh(a_obj)
    if bm_a is None:
        return None
    try:
        bm_a.faces.ensure_lookup_table()
        acc = mathutils.Vector((0.0, 0.0, 0.0))
        cnt = 0
        for fi, _fj in overlaps[:120]:
            if 0 <= fi < len(bm_a.faces):
                acc += bm_a.faces[fi].calc_center_median()
                cnt += 1
        if cnt == 0:
            return None
        return region_words(world_bbox(a_obj), acc / cnt)
    finally:
        bm_a.free()


def _clipping_findings(scope_names, live_names, reports):
    from . import introspect
    res = introspect.check_contacts({"targets": list(scope_names)})
    candidates = set()
    for c in res.get("contacts", []):
        for p in c.get("penetrating", []):
            candidates.add(frozenset((c["object"], p["other"])))

    depths = {}
    open_shell = set()
    for key in candidates:
        a, b = tuple(key)
        a_open = reports.get(a, {}).get("boundary_edges", 0) > 0
        b_open = reports.get(b, {}).get("boundary_edges", 0) > 0
        if a_open or b_open:
            depths[key] = None
            open_shell.add(key)
            continue
        d = _true_penetration_mm(a, b)
        if d >= _CLIP_FLOOR_MM:
            depths[key] = d
        elif _min_bbox_overlap_mm(a, b) >= 1.0:
            depths[key] = None

    intended_in_scope = 0
    new = []
    deeper = []
    for key, depth in depths.items():
        a, b = tuple(key)
        e = _intent_for_pair(_CLIPPING, a, b)
        if e is not None:
            max_d = e.get("max_depth")
            if max_d is not None and depth is not None and depth > max_d + _CLIP_FLOOR_MM:
                new.append({
                    "a": a,
                    "b": b,
                    "depth_mm": depth,
                    "message": (
                        f"{a}↔{b} {depth}mm EXCEEDS declared max {max_d}mm"
                    ),
                })
                continue
            e["status"] = "holding"
            intended_in_scope += 1
            d0 = e.get("depth_at_decl")
            if depth is not None and d0 and depth > 2 * d0 + 0.5:
                deeper.append({"a": a, "b": b, "now": depth, "then": d0})
        else:
            reg = _clip_region_hint(a, b)
            loc_str = f" at {reg} of {a}" if reg else ""
            if depth is not None:
                msg = f"{a}↔{b} {depth}mm{loc_str}"
            elif key in open_shell:
                msg = f"{a}↔{b} (contact, open shell){loc_str}"
            else:
                msg = f"{a}↔{b} (overlap){loc_str}"
            new.append({"a": a, "b": b, "depth_mm": depth, "region": reg, "message": msg})

    # B20 fix: before declaring a touched intent VANISHED, verify directly via
    # full-res BVH overlap so sampling strides can never cause false flicker.
    vanished = []
    for e in _intents:
        if e["check"] != _CLIPPING:
            continue
        a, b = e["a"], e["b"]
        a_obj = bpy.data.objects.get(a)
        b_obj = bpy.data.objects.get(b)
        is_obj_pair = a_obj is not None and b_obj is not None
        touched = a in scope_names or b in scope_names
        if is_obj_pair and touched and a in live_names and b in live_names:
            pair = frozenset((a, b))
            if pair in depths:
                e["status"] = "holding"
            elif _bvh_pairs_overlap(a_obj, b_obj):
                e["status"] = "holding"
                intended_in_scope += 1
            else:
                e["status"] = "vanished"
                vanished.append({"a": a, "b": b, "reason": e.get("reason", "")})

    return {
        "declared": len([e for e in _intents if e["check"] == _CLIPPING]),
        "new": new,
        "vanished": vanished,
        "deeper": deeper,
        "intended_in_scope": intended_in_scope,
    }


def _open_boundary_findings(scope, reports):
    undeclared = []
    intended = 0
    sealed = []
    scope_names = {o.name for o in scope}
    for o in scope:
        b = reports.get(o.name, {}).get("boundary_loops", 0)
        if b <= 0:
            continue
        decl = _single_intent(_OPEN_BOUNDARY, o.name)
        if decl is not None:
            decl["status"] = "holding"
            intended += 1
        else:
            undeclared.append({"object": o.name, "loops": b})
    for e in _intents:
        if e["check"] != _OPEN_BOUNDARY:
            continue
        name = e["a"]
        if name in scope_names and reports.get(name, {}).get("boundary_loops", None) == 0:
            e["status"] = "vanished"
            sealed.append({"object": name, "reason": e.get("reason", "")})
    return {
        "declared": len([e for e in _intents if e["check"] == _OPEN_BOUNDARY]),
        "undeclared": undeclared,
        "intended": intended,
        "sealed": sealed,
    }


def _render_line(intent_free, clip, ob, excluded, verbose=False, sx=None, bf=None):
    cap = 999 if verbose else 4
    segs = []
    by_check = {}
    for f in intent_free:
        by_check.setdefault(f["check"], []).append(f["message"])
    for check in _INTENT_FREE:
        msgs = by_check.get(check)
        if msgs:
            shown = "; ".join(msgs[:cap])
            more = "" if verbose or len(msgs) <= cap else f" …(+{len(msgs) - cap})"
            segs.append(f"{check} {len(msgs)}: {shown}{more}")

    cl = []
    if clip["declared"]:
        cl.append(f"{clip['declared']} intended")
    if clip["new"]:
        shown = ", ".join(n["message"] for n in clip["new"][:cap])
        more = "" if verbose or len(clip["new"]) <= cap else f" …(+{len(clip['new']) - cap})"
        cl.append(f"{len(clip['new'])} new: {shown}{more}")
    for v in clip["vanished"][:cap]:
        cl.append(f"VANISHED {v['a']}↔{v['b']}")
    for d in clip.get("deeper", [])[:cap]:
        cl.append(f"DEEPER {d['a']}↔{d['b']} {d['now']}mm vs {d['then']}mm")
    if cl:
        segs.append("clipping " + " · ".join(cl))

    if ob:
        for s in ob.get("sealed", [])[:cap]:
            segs.append(f"SEALED {s['object']}")
        und = ob.get("undeclared", [])
        if und:
            shown = ", ".join(f"{u['object']}({u['loops']})" for u in und[:cap])
            more = "" if verbose or len(und) <= cap else f" …(+{len(und) - cap})"
            segs.append(f"open_boundary {len(und)}: {shown}{more}")
        if ob.get("declared"):
            segs.append(f"{ob['declared']} boundary intended")

    if sx:
        for v in (sx.get("vanished") or [])[:cap]:
            segs.append(f"VANISHED self_intersection {v['object']}")
        if sx.get("intended"):
            segs.append(f"{sx['intended']} self_intersection intended")

    if bf:
        for v in (bf.get("vanished") or [])[:cap]:
            segs.append(f"VANISHED below_floor {v['object']}")
        if bf.get("intended"):
            segs.append(f"{bf['intended']} below_floor intended")

    excl = f"  [{len(excluded)} excluded]" if excluded else ""
    if not segs:
        return f"validate: clean{excl}"
    return "validate: " + " | ".join(segs) + excl


def run_validate(touched_names=None, scene_wide=False, verbose=False, include_quality=True):
    if is_global_off():
        return {
            "off": True,
            "scope": "global",
            "passed": None,
            "line": "validate: OFF (human override)",
        }
    _prune_dead_intents()

    scene = scene_mesh_objects()
    excluded = [o.name for o in scene if mesh_excluded(o.name)]
    live = [o for o in scene if o.name not in excluded]
    live_names = {o.name for o in live}

    if scene_wide or not touched_names:
        scope = list(live)
    else:
        want = {n for n in touched_names if n in live_names}
        scope = [o for o in live if o.name in want]
    scope_names = {o.name for o in scope}

    if not scope:
        line = f"validate: {len(excluded)} excluded" if excluded else "validate: (no meshes in scope)"
        return {
            "off": False,
            "passed": True,
            "excluded": excluded,
            "intent_free": [],
            "clipping": {"declared": len([e for e in _intents if e["check"] == _CLIPPING]),
                         "new": [], "vanished": [], "deeper": [], "intended_in_scope": 0},
            "open_boundary": {"declared": 0, "undeclared": [], "intended": 0, "sealed": []},
            "self_intersection": {"declared": 0, "intended": 0, "vanished": []},
            "below_floor": {"declared": 0, "intended": 0, "vanished": []},
            "line": line,
        }

    intent_free = []
    self_x_intended = 0
    self_x_vanished = []
    bf_intended = 0
    bf_vanished = []

    for pair in _coplanar_pairs(live, _EPS):
        if pair["a"] in scope_names or pair["b"] in scope_names:
            intent_free.append({
                "check": "z_fight",
                "message": (
                    f"{pair['a']}↔{pair['b']} coplanar at {pair['axis']}={pair['coord']} "
                    f"({pair['overlap_mm'][0]}×{pair['overlap_mm'][1]}mm)"
                ),
            })

    reports = {}
    for o in scope:
        r = _check_single_mesh(o)
        if r is not None:
            reports[o.name] = r

    for o in scope:
        zmin = surface_zmin(o)
        below = zmin < -_EPS
        decl_bf = _single_intent(_BELOW_FLOOR, o.name) if below else None
        if below and decl_bf is not None:
            decl_bf["status"] = "holding"
            bf_intended += 1
        elif below:
            intent_free.append({
                "check": "below_floor",
                "object": o.name,
                "message": f"{o.name} dips {round(-zmin * 1000, 1)}mm below z=0",
            })

        r = reports.get(o.name, {})
        if r.get("inverted_normals"):
            intent_free.append({
                "check": "inverted_normals",
                "object": o.name,
                "message": f"{o.name} normals inverted (negative signed volume)",
            })
        deg = r.get("zero_area_faces", 0)
        if deg:
            intent_free.append({
                "check": "degenerate",
                "object": o.name,
                "message": f"{o.name} has {deg} zero-area face(s)",
            })
        nm = r.get("non_manifold_edges", 0)
        if nm:
            intent_free.append({
                "check": "non_manifold",
                "object": o.name,
                "message": f"{o.name} has {nm} non-manifold edge(s)",
            })
        sx_count = r.get("self_intersections", 0)
        decl_sx = _single_intent(_SELF_INTERSECTION, o.name)
        if sx_count and decl_sx is not None:
            decl_sx["status"] = "holding"
            self_x_intended += 1
        elif sx_count:
            intent_free.append({
                "check": "self_intersection",
                "object": o.name,
                "message": f"{o.name} has {sx_count} self-intersection(s)",
            })
        if not r.get("euler_ok", True):
            intent_free.append({
                "check": "inconsistent_topology",
                "object": o.name,
                "message": (
                    f"{o.name} impossible topology (χ={r.get('euler_characteristic')}, "
                    f"{r.get('boundary_loops')} boundary loop(s))"
                ),
            })

    for e in _intents:
        if e["check"] != _SELF_INTERSECTION:
            continue
        token = e["a"]
        members = [o.name for o in scope if _token_matches(token, o.name)]
        if members and all(reports.get(n, {}).get("self_intersections", 0) == 0 for n in members):
            e["status"] = "vanished"
            self_x_vanished.append({"object": token, "reason": e.get("reason", "")})

    for e in _intents:
        if e["check"] != _BELOW_FLOOR:
            continue
        token = e["a"]
        members = [o for o in scope if _token_matches(token, o.name)]
        if members and all(surface_zmin(o) >= -_EPS for o in members):
            e["status"] = "vanished"
            bf_vanished.append({"object": token, "reason": e.get("reason", "")})

    clip = _clipping_findings(scope_names, live_names, reports)
    ob = _open_boundary_findings(scope, reports)

    sx = {
        "intended": self_x_intended,
        "vanished": self_x_vanished,
        "declared": len([e for e in _intents if e["check"] == _SELF_INTERSECTION]),
    }
    bf = {
        "intended": bf_intended,
        "vanished": bf_vanished,
        "declared": len([e for e in _intents if e["check"] == _BELOW_FLOOR]),
    }
    passed = (
        not intent_free
        and not clip["new"]
        and not clip["vanished"]
        and not clip.get("deeper")
        and not ob["sealed"]
        and not self_x_vanished
        and not bf_vanished
    )
    line = _render_line(intent_free, clip, ob, excluded, verbose, sx=sx, bf=bf)

    out = {
        "off": False,
        "passed": passed,
        "excluded": excluded,
        "intent_free": intent_free,
        "clipping": clip,
        "open_boundary": ob,
        "self_intersection": sx,
        "below_floor": bf,
        "line": line,
    }
    if include_quality:
        q = quality.quality_report({"targets": list(scope_names)})
        if q.get("success"):
            out["quality_summary"] = q.get("summary_line", "")
            out["quality"] = {
                "avg_quad_pct": q.get("avg_quad_pct", 0.0),
                "total_eval_tris": q.get("total_eval_tris", 0),
                "total_gn_instances": q.get("total_gn_instances", 0),
                "reports": q.get("reports", []),
            }
    return out


# ── Intent CRUD ───────────────────────────────────────────────────────────────

def add_intent(a, b, reason, check=_CLIPPING, source="agent", max_depth=None):
    _ensure_grounded()
    if check not in _DECLARABLE:
        return {
            "error": (
                f"check={check!r} is not declarable. Declarable: "
                f"{', '.join(sorted(_DECLARABLE))}."
            )
        }
    if check in _SINGLE_PART_CHECKS and not b:
        b = a
    if not a or not b:
        return {"error": "expect needs both objects (a, b)"}
    if not (reason or "").strip():
        return {"error": "expect needs a non-empty reason"}
    e = _find_intent(check, a, b)
    if e is None:
        e = {
            "check": check,
            "a": a,
            "b": b,
            "reason": reason.strip(),
            "status": "holding",
            "source": source,
        }
        _intents.append(e)
    else:
        e["reason"] = reason.strip()
        e["source"] = source
    if check == _CLIPPING:
        e["max_depth"] = max_depth
        try:
            e["depth_at_decl"] = _true_penetration_mm(a, b)
        except Exception:
            e["depth_at_decl"] = None
    _persist_intents()
    return {"success": True, "intent": dict(e)}


def revoke_intent(a, b, check=_CLIPPING):
    _ensure_grounded()
    if check in _SINGLE_PART_CHECKS and not b:
        b = a
    e = _find_intent(check, a, b)
    if e is None:
        return {"error": f"no declared {check} intent for {a}↔{b}"}
    _intents.remove(e)
    _persist_intents()
    return {"success": True, "revoked": {"check": check, "a": a, "b": b}}


def list_intents():
    _ensure_grounded()
    return [dict(e) for e in _intents]


# ── Socket-addressable tools ──────────────────────────────────────────────────

def validate_run(params=None):
    params = params or {}
    touched = params.get("targets")
    if isinstance(touched, str) and touched.strip():
        touched = [s.strip() for s in touched.split(",") if s.strip()]
    else:
        touched = None
    return {
        "success": True,
        **run_validate(
            touched_names=touched,
            scene_wide=not touched,
            verbose=bool(params.get("verbose")),
            include_quality=bool(params.get("include_quality", True)),
        ),
    }


def validate_expect(params):
    check = (params.get("check") or _CLIPPING).strip()
    md = params.get("max_depth")
    return add_intent(
        params.get("a", ""),
        params.get("b", ""),
        params.get("reason", ""),
        check=check,
        source="agent",
        max_depth=(float(md) if md not in (None, "", 0) else None),
    )


def validate_forget(params):
    check = (params.get("check") or _CLIPPING).strip()
    return revoke_intent(params.get("a", ""), params.get("b", ""), check=check)


def validate_intended(params=None):
    return {"success": True, "intents": list_intents(), "global_off": is_global_off()}


TOOLS = {
    "validate_run": validate_run,
    "validate_expect": validate_expect,
    "validate_forget": validate_forget,
    "validate_intended": validate_intended,
    "quality_report": quality.quality_report,
}
