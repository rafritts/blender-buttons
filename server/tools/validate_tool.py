"""validate — structural correctness floor + persistent expect tripwires + quality gate."""

from typing import Literal

from server._core import call_blender, mcp
from ._common import tag, unknown

_OPS = ["run", "quality", "expect", "forget", "intended"]


@mcp.tool(name="validate")
def validate_tool(
    op: Literal["run", "quality", "expect", "forget", "intended"] = "run",
    targets: tag(str, "[run/quality] comma-list or collection name (empty = all visible meshes).") = "",
    verbose: tag(bool, "[run] list every finding without truncation.") = False,
    a: tag(str, "[expect/forget] object or collection name.") = "",
    b: tag(str, "[expect/forget] counterpart object/collection (clipping only).") = "",
    check: tag(str, "[expect/forget] clipping | open_boundary | self_intersection | below_floor.") = "clipping",
    reason: tag(str, "[expect] why this condition is intentional (required).") = "",
    max_depth: tag(float, "[expect] optional max penetration depth in mm for clipping.") = None,
) -> str:
    """
    Structural correctness + anti-triangle-soup quality gate.
    """
    o = op.lower().strip()
    if o == "run":
        res = call_blender("validate_run", {"targets": targets, "verbose": verbose})
        if not res.get("success"):
            return res.get("error", "validate failed")
        lines = [res.get("line", "validate: ?")]
        if res.get("quality_summary"):
            lines.append(res["quality_summary"])
        return "\n".join(lines)
    if o == "quality":
        res = call_blender("quality_report", {"targets": targets})
        if not res.get("success"):
            return res.get("error", "quality failed")
        lines = [res.get("summary_line", "")]
        for r in res.get("reports", []):
            flag = "OK" if r["clean"] else "!"
            gn = f", {r['gn_instances']} GN inst" if r["gn_instances"] else ""
            uv = f"uv={len(r['uv_layers'])}" + (f"(p95={r['uv_stretch_p95']}x)" if r["uv_stretch_p95"] else "")
            lines.append(
                f"  [{flag}] {r['object']}: {r['quad_pct']}%q/{r['tri_pct']}%t/{r['ngon_pct']}%n "
                f"cage={r['cage_faces']}f eval={r['eval_tris']}t{gn} poles6+={r['high_valence_poles']} {uv}"
            )
            if r["issues"]:
                lines.append("        issues: " + "; ".join(r["issues"]))
        return "\n".join(lines)
    if o == "expect":
        d = call_blender(
            "validate_expect",
            {"a": a, "b": b, "check": check, "reason": reason, "max_depth": max_depth},
        )
        if not d.get("success"):
            return d.get("error", "expect failed")
        it = d["intent"]
        return f"✓ expect {it['check']}: {it['a']}↔{it['b']} ({it['reason']})"
    if o == "forget":
        d = call_blender("validate_forget", {"a": a, "b": b, "check": check})
        if not d.get("success"):
            return d.get("error", "forget failed")
        rv = d["revoked"]
        return f"✓ forgot {rv['check']}: {rv['a']}↔{rv['b']}"
    if o == "intended":
        d = call_blender("validate_intended", {})
        intents = d.get("intents") or []
        if not intents:
            return f"intended: (none)  global_off={d.get('global_off')}"
        lines = [f"intended ({len(intents)}, global_off={d.get('global_off')}):"]
        for it in intents:
            lines.append(f"  [{it.get('status', '?')}] {it['check']}: {it['a']}↔{it['b']} — {it.get('reason', '')}")
        return "\n".join(lines)
    return unknown("validate", "op", op, _OPS)
