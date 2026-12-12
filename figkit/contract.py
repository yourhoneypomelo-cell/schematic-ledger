"""Contract reader, work-order loader, status computer, and atomic result.json writer (W2 / T13, AC2, AC12).

Supports all observed `output_contract` shapes:
  1. List of field names (e.g. challenge-83d4f050 interface-example).
  2. Mapping from output name to {type, required, value} (e.g. organizer-local-v1).
  3. JSON-schema object ({type: "object", required: [...], properties: {...}}).
  4. Absent contract -> standard 7 fields with an exception note.

Pure Python standard library (Python 3.8+).
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

DEFAULT_CONTRACT_FIELDS = (
    "case_id",
    "status",
    "editable_source",
    "export_artifact",
    "content_map",
    "compliance_checks",
    "exceptions",
)

MAX_RESULT_BYTES = 32768


@dataclass
class CaseContract:
    case_id: str
    shape: str  # "list", "mapping", "schema", "default"
    required_fields: list[str]
    field_specs: dict[str, dict[str, Any]] = field(default_factory=dict)
    raw_case: dict[str, Any] = field(default_factory=dict)
    workorder: dict[str, Any] = field(default_factory=dict)
    workorder_path: Optional[Path] = None
    task_text: str = ""
    task_path: Optional[Path] = None
    output_root: Optional[Path] = None
    notes: list[str] = field(default_factory=list)


def _find_file(search_dirs: list[Path], candidates: tuple[str, ...]) -> Optional[Path]:
    for base in search_dirs:
        if not base or not base.is_dir():
            continue
        for rel in candidates:
            p = base / rel
            if p.is_file():
                return p
    return None


def load_case_contract(input_dir: Path, extra_dirs: Optional[list[Path]] = None) -> CaseContract:
    """Read case.json, task.md, and figure-workorder.json across standard input locations."""
    search_dirs = [input_dir]
    if extra_dirs:
        search_dirs.extend(extra_dirs)

    notes: list[str] = []
    raw_case: dict[str, Any] = {}
    case_path = _find_file(search_dirs, ("case.json", "input/case.json"))
    if case_path is not None:
        try:
            raw_case = json.loads(case_path.read_text(encoding="utf-8-sig", errors="replace"))
        except Exception as exc:
            notes.append(f"Failed to parse {case_path.name}: {exc}")
    else:
        notes.append("case.json not found in input directory; using default 7-field contract")

    case_id = str(raw_case.get("case_id") or input_dir.name or "UNKNOWN-CASE")
    oc = raw_case.get("output_contract")
    shape = "default"
    required_fields: list[str] = list(DEFAULT_CONTRACT_FIELDS)
    field_specs: dict[str, dict[str, Any]] = {}

    if isinstance(oc, list) and oc:
        shape = "list"
        required_fields = []
        for item in oc:
            if isinstance(item, dict):
                nm = str(item.get("name") or item.get("field") or item.get("key") or "").strip()
                if nm:
                    required_fields.append(nm)
                    field_specs[nm] = dict(item)
            else:
                required_fields.append(str(item))
    elif isinstance(oc, dict) and oc:
        if oc.get("type") == "object" and isinstance(oc.get("properties"), dict):
            shape = "schema"
            props = oc["properties"]
            req = oc.get("required") or list(props.keys())
            required_fields = [str(k) for k in req]
            for k, v in props.items():
                if isinstance(v, dict):
                    field_specs[str(k)] = dict(v)
        elif isinstance(oc.get("required_fields"), list) or isinstance(oc.get("fields"), (list, dict)):
            raw_rf = oc.get("required_fields") if isinstance(oc.get("required_fields"), list) else oc.get("fields")
            if isinstance(raw_rf, dict):
                shape = "mapping"
                required_fields = [str(k) for k in raw_rf.keys()]
                for k, v in raw_rf.items():
                    field_specs[str(k)] = dict(v) if isinstance(v, dict) else {"value": v}
            else:
                shape = "list"
                required_fields = [str(x.get("name") or x.get("field") or x) if isinstance(x, dict) else str(x) for x in raw_rf]
            for core in ("case_id", "status"):
                if core not in required_fields:
                    required_fields.insert(0 if core == "case_id" else 1, core)
        else:
            shape = "mapping"
            required_fields = [str(k) for k in oc.keys()]
            for k, v in oc.items():
                field_specs[str(k)] = dict(v) if isinstance(v, dict) else {"value": v}
            # Ensure case_id and status remain present in result.json
            for core in ("case_id", "status"):
                if core not in required_fields:
                    required_fields.insert(0 if core == "case_id" else 1, core)
    else:
        if case_path is not None:
            notes.append("output_contract absent or empty in case.json; using default 7 fields")

    # Locate work order / drawing spec JSON across heterogeneous organizer layouts
    wo_path = _find_file(
        search_dirs,
        (
            "artifacts/figure-workorder.json",
            "figure-workorder.json",
            "workorder.json",
            "artifacts/workorder.json",
            "brief/drawing_spec.json",
            "drawing_spec.json",
            "brief/spec.json",
            "spec.json",
            "relations.json",
        ),
    )
    if wo_path is None and input_dir.is_dir():
        for pat in ("*workorder*.json", "*spec*.json", "*brief*.json"):
            for cand in sorted(input_dir.rglob(pat)):
                if cand.name.lower() != "case.json" and "gold" not in {p.lower() for p in cand.parts}:
                    wo_path = cand
                    break
            if wo_path is not None:
                break
    workorder: dict[str, Any] = {}
    if wo_path is not None:
        try:
            workorder = json.loads(wo_path.read_text(encoding="utf-8-sig", errors="replace"))
        except Exception as exc:
            notes.append(f"Failed to parse workorder {wo_path.name}: {exc}")

    # Locate task.md
    task_path = _find_file(search_dirs, ("task.md", "prompt.md"))
    task_text = ""
    if task_path is not None:
        task_text = task_path.read_text(encoding="utf-8-sig", errors="replace")

    out_root = Path(raw_case["output_root"]) if raw_case.get("output_root") else None
    return CaseContract(
        case_id=case_id,
        shape=shape,
        required_fields=required_fields,
        field_specs=field_specs,
        raw_case=raw_case,
        workorder=workorder,
        workorder_path=wo_path,
        task_text=task_text,
        task_path=task_path,
        output_root=out_root,
        notes=notes,
    )


def compute_status(
    *,
    has_figure: bool,
    compliance_checks: list[dict[str, Any]],
    missing_deliverables: Optional[list[str]] = None,
    stage: str = "build",
    missing_material: Optional[list[Any]] = None,
) -> str:
    """Compute honest run status strictly from deliverables and check verdicts."""
    if stage == "scan":
        return "partial"
    if not has_figure:
        return "failed"
    if missing_deliverables or missing_material:
        return "partial"
    if any(c.get("verdict") == "fail" for c in compliance_checks):
        return "partial"
    return "complete"


def _coerce_to_field_spec(val: Any, spec: dict[str, Any], key: str, out_dir: Path) -> Any:
    """Coerce a payload value to match a declared JSON-Schema `type`/`enum` when `contract.shape == 'schema'`."""
    if not isinstance(spec, dict):
        return val
    raw_t = spec.get("type")
    types = [str(t).lower() for t in raw_t] if isinstance(raw_t, list) else ([str(raw_t).lower()] if raw_t else [])
    enum_vals = spec.get("enum") if isinstance(spec.get("enum"), list) else None

    def _apply_enum(v: Any) -> Any:
        if enum_vals and isinstance(v, str) and v not in enum_vals:
            low_map = {str(e).lower(): e for e in enum_vals if isinstance(e, str)}
            vl = v.lower()
            if vl in low_map:
                return low_map[vl]
            syn = {
                "complete": ("success", "ok", "done", "pass"),
                "success": ("complete", "ok", "done", "pass"),
                "ok": ("complete", "success", "done"),
                "partial": ("incomplete", "warning", "warn"),
                "failed": ("error", "fail"),
            }
            for cand_s in syn.get(vl, ()):
                if cand_s in low_map:
                    return low_map[cand_s]
        return v

    if not types:
        return _apply_enum(val)

    def _matches(v: Any, t: str) -> bool:
        if t == "null":
            return v is None
        if t in ("string", "path"):
            return isinstance(v, str)
        if t == "array":
            return isinstance(v, list)
        if t == "object":
            return isinstance(v, dict)
        if t == "boolean":
            return isinstance(v, bool)
        if t == "integer":
            return isinstance(v, int) and not isinstance(v, bool)
        if t == "number":
            return isinstance(v, (int, float)) and not isinstance(v, bool)
        return True

    if any(_matches(val, t) for t in types):
        return _apply_enum(val)

    primary = next((t for t in types if t != "null"), types[0])
    if primary in ("string", "path"):
        if val is None:
            fname = str(spec.get("value") or "")
            return str(out_dir / fname) if (primary == "path" and fname) else ""
        if isinstance(val, dict):
            if "path" in val:
                return _apply_enum(str(val["path"] or ""))
            for cand_k in ("svg", "png", "pdf", "value", "status", "summary"):
                if val.get(cand_k) is not None:
                    return _apply_enum(str(val[cand_k]))
            return json.dumps(val, ensure_ascii=False)
        if isinstance(val, list):
            parts = [str(x.get("path") if isinstance(x, dict) and x.get("path") else x) for x in val[:6]]
            return _apply_enum("; ".join(parts))
        return _apply_enum(str(val))
    if primary == "array":
        if val is None:
            return []
        item_spec = spec.get("items") if isinstance(spec.get("items"), dict) else {}
        wants_str = str(item_spec.get("type") or "").lower() in ("string", "path")
        if isinstance(val, dict):
            if key == "exceptions":
                flat: list[dict[str, Any]] = []
                for cls_k, items in val.items():
                    if isinstance(items, list):
                        for it in items:
                            if isinstance(it, dict):
                                flat.append({"class": cls_k, **it})
                            else:
                                flat.append({"class": cls_k, "note": str(it)})
                return [json.dumps(x, ensure_ascii=False) for x in flat] if wants_str else flat
            if isinstance(val.get("formats"), dict) and val["formats"]:
                return [str(p) for p in val["formats"].values() if p]
            if val.get("saved_files") and isinstance(val["saved_files"], list):
                return [str(sf.get("path") or sf) for sf in val["saved_files"]]
            if isinstance(val.get("items"), list) and wants_str:
                paths = [str(it.get("path") or it) for it in val["items"] if (isinstance(it, dict) and it.get("path")) or isinstance(it, str)]
                if paths:
                    return paths
            if val.get("path"):
                return [str(val["path"])]
            return [json.dumps(val, ensure_ascii=False)] if wants_str else [val]
        return [str(val)] if wants_str else [val]
    if primary == "object":
        if isinstance(val, str):
            return {"path": val} if ("path" in key.lower() or key in ("editable_source", "export_artifact")) else {"value": val}
        if isinstance(val, list):
            return {"items": val}
        return {}
    if primary == "boolean":
        return bool(val)
    if primary == "integer":
        try:
            return int(val)
        except Exception:
            return 0
    if primary == "number":
        try:
            return float(val)
        except Exception:
            return 0.0
    return val


def _ensure_contract_fields(payload: dict[str, Any], contract: CaseContract, out_dir: Path) -> dict[str, Any]:
    """Ensure every field demanded by contract exists with appropriate shape while putting summary first."""
    ordered: dict[str, Any] = {}
    # Put summary first (<= 10 lines) per AC12
    summary = payload.get("summary")
    if isinstance(summary, list):
        summary = summary[:10]
    elif isinstance(summary, str):
        summary = summary.splitlines()[:10]
    else:
        summary = [f"case_id={contract.case_id} status={payload.get('status', 'partial')}"]
    ordered["summary"] = summary
    ordered["case_id"] = payload.get("case_id") or contract.case_id
    ordered["status"] = payload.get("status", "partial")
    if contract.shape == "schema":
        for core_k in ("summary", "case_id", "status"):
            if core_k in contract.field_specs:
                ordered[core_k] = _coerce_to_field_spec(ordered[core_k], contract.field_specs[core_k], core_k, out_dir)

    # Fill all remaining contract fields in order
    for key in contract.required_fields:
        if key in ordered:
            continue
        spec = contract.field_specs.get(key, {})
        if key in payload:
            val = payload[key]
        else:
            if spec.get("type") == "path":
                fname = str(spec.get("value") or f"{key}.txt")
                val = str(out_dir / fname)
            elif key in ("editable_source", "export_artifact"):
                val = {"path": ""}
            elif key in ("content_map", "compliance_checks"):
                val = []
            elif key == "exceptions":
                val = {"missing_material": [], "undecidable": [], "run_failure": [], "notes": list(contract.notes)}
            else:
                val = {}
        if contract.shape == "schema" and spec:
            val = _coerce_to_field_spec(val, spec, key, out_dir)
        ordered[key] = val

    # Preserve all extra audit keys (human_confirmation, build_history, rework_record, selfcheck, etc.)
    for k, v in payload.items():
        if k not in ordered:
            ordered[k] = _coerce_to_field_spec(v, contract.field_specs[k], k, out_dir) if (contract.shape == "schema" and k in contract.field_specs) else v
    return ordered


def resolve_contract_file_targets(contract: CaseContract, out_dir: Path) -> list[tuple[str, str, Path]]:
    """Extract any custom output filenames declared in output_contract or workorder.

    Returns list of (contract_key, artifact_kind, dest_path) strictly confined inside `out_dir`.
    artifact_kind is one of: 'svg', 'png', 'pdf', 'tiff', 'eps', 'report', 'content_map', 'compliance_report', 'edit_record'.
    """
    ext_to_kind = {
        ".svg": "svg",
        ".png": "png",
        ".pdf": "pdf",
        ".tiff": "tiff",
        ".tif": "tiff",
        ".eps": "eps",
    }
    raw_pairs: list[tuple[str, str]] = []
    for k, spec in contract.field_specs.items():
        if not isinstance(spec, dict):
            continue
        val = spec.get("value") or spec.get("filename") or spec.get("path")
        if isinstance(val, str) and val.strip():
            raw_pairs.append((k, val.strip()))

    for src_dict in (contract.workorder, contract.raw_case):
        if not isinstance(src_dict, dict):
            continue
        for wo_key in ("output_files", "deliverables", "required_outputs", "outputs", "expected_files"):
            wf = src_dict.get(wo_key)
            if isinstance(wf, dict):
                for k, val in wf.items():
                    if isinstance(val, str) and val.strip():
                        raw_pairs.append((str(k), val.strip()))
            elif isinstance(wf, list):
                for idx, val in enumerate(wf):
                    if isinstance(val, str) and val.strip():
                        raw_pairs.append((f"{wo_key}_{idx}", val.strip()))

    out_root = out_dir.resolve()
    targets: list[tuple[str, str, Path]] = []
    seen_dests: set[str] = set()
    for key, rel in raw_pairs:
        # Guard against directory traversal or absolute/Unix-rooted paths outside out_dir
        p_raw = Path(rel)
        rel_fwd = rel.replace("\\", "/")
        if p_raw.is_absolute() or rel_fwd.startswith("/"):
            try:
                p_raw.resolve().relative_to(out_root)
                dest = p_raw.resolve()
            except ValueError:
                dest = out_root / p_raw.name
        else:
            rel_norm = rel_fwd.lstrip("./")
            for pref in ("output/", "outputs/", f"{out_root.name}/"):
                if rel_norm.lower().startswith(pref.lower()) and len(rel_norm) > len(pref):
                    rel_norm = rel_norm[len(pref):]
                    break
            cand = (out_root / rel_norm).resolve()
            try:
                cand.relative_to(out_root)
                dest = cand
            except ValueError:
                dest = out_root / p_raw.name

        suf = dest.suffix.lower()
        name_l = dest.name.lower()
        key_l = key.lower()
        if suf == ".png" and ("before_after" in name_l or "before_after" in key_l):
            kind = "before_after"
        elif suf == ".png" and ("difference" in name_l or "diff_png" in key_l or "pixel_diff" in key_l):
            kind = "difference"
        else:
            kind = ext_to_kind.get(suf, "")
        if not kind:
            if suf == ".md" and any(k in name_l or k in key_l for k in ("report", "change", "changelog", "summary")):
                kind = "report"
            elif suf == ".json":
                if "content_map" in name_l or "content_map" in key_l:
                    kind = "content_map"
                elif "compliance" in name_l or "compliance" in key_l:
                    kind = "compliance_report"
                elif "edit" in name_l or "edit" in key_l:
                    kind = "edit_record"
        if not kind:
            continue
        dkey = f"{key}:{dest}"
        if dkey not in seen_dests:
            seen_dests.add(dkey)
            targets.append((key, kind, dest))
    return targets


def mirror_contract_deliverables(
    contract: CaseContract,
    out_dir: Path,
    format_paths: dict[str, Path],
    aux_paths: Optional[dict[str, Path]] = None,
) -> dict[str, str]:
    """Copy produced deliverables to any custom filenames named in output_contract/workorder.

    Returns `{contract_key: str(dest_path)}` for keys present in `contract.required_fields`.
    """
    src_map: dict[str, Path] = dict(format_paths)
    if aux_paths:
        src_map.update({k: v for k, v in aux_paths.items() if v is not None})

    tgts = resolve_contract_file_targets(contract, out_dir)
    kind_dests: dict[str, set[Path]] = {}
    for _, kind, dest in tgts:
        kind_dests.setdefault(kind, set()).add(dest.resolve())
    mirrored: dict[str, str] = {}
    for key, kind, dest in tgts:
        src = src_map.get(kind)
        if src is None or not src.is_file():
            continue
        # P1-5: Only skip mirroring when >1 distinct non-default output filenames exist for the same format
        other_dests = kind_dests.get(kind, set()) - {src.resolve()}
        if kind in ("svg", "png", "pdf", "tiff", "eps") and len(other_dests) > 1 and dest.stem != src.stem:
            if dest.is_file():
                if key in contract.required_fields or key in contract.field_specs:
                    mirrored[key] = str(dest)
                continue
            if re.search(r"(?:panel|fig|figure)[_-]?[a-z0-9]+$", dest.stem.lower()) and not dest.stem.lower().startswith("figure"):
                continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src.resolve() != dest.resolve():
            shutil.copy2(src, dest)
        if key in contract.required_fields or key in contract.field_specs:
            mirrored[key] = str(dest)

    # Mirror versions/before_after.png to <out>/before_after.png when root before_after.png is requested
    src_ba = src_map.get("before_after")
    if src_ba is not None and src_ba.is_file():
        root_ba = (out_dir / "before_after.png").resolve()
        if src_ba.resolve() != root_ba:
            req_blob = "\n".join(
                x for x in (
                    contract.task_text or "",
                    json.dumps(contract.workorder, ensure_ascii=False) if contract.workorder else "",
                    json.dumps(contract.raw_case, ensure_ascii=False) if contract.raw_case else "",
                ) if x
            )
            wants_root_ba = bool(
                re.search(r"(?<![A-Za-z0-9_/\\])before_after\.png\b|(?:output|outputs)/before_after\.png\b", req_blob, re.I)
                or any("before_after" in k.lower() for k in list(contract.required_fields) + list(contract.field_specs))
            )
            if wants_root_ba:
                shutil.copy2(src_ba, root_ba)
                for k in list(contract.required_fields) + list(contract.field_specs):
                    if "before_after" in k.lower() and k not in mirrored:
                        mirrored[k] = str(root_ba)
    return mirrored


def _prioritize_checks(checks: list[Any], limit: int) -> list[Any]:
    """Keep all fail/warn/not_run checks first before slicing pass checks under size cap."""
    if len(checks) <= limit:
        return checks
    priority = [c for c in checks if isinstance(c, dict) and c.get("verdict") in ("fail", "warn", "not_run")]
    passing = [c for c in checks if not (isinstance(c, dict) and c.get("verdict") in ("fail", "warn", "not_run"))]
    if len(priority) >= limit:
        return priority[:limit]
    return priority + passing[: limit - len(priority)]


def _trim_to_size_cap(data: dict[str, Any], max_bytes: int = MAX_RESULT_BYTES) -> dict[str, Any]:
    """Keep result.json strictly <= 32 KB (incl. trailing LF) while preserving ALL non-pass checks and side-file pointers."""
    cap = max(1, max_bytes - 1)
    encoded = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    if len(encoded) <= cap:
        return data

    trimmed = copy.deepcopy(data)
    # 0. Offload bulky selfcheck per-defect detail rows first while keeping full summary counts
    sc = trimmed.get("selfcheck")
    if isinstance(sc, dict) and isinstance(sc.get("results"), list) and len(sc["results"]) > 4:
        trimmed["selfcheck"] = {k: v for k, v in sc.items() if k != "results"}
        trimmed["selfcheck"]["results_omitted"] = len(sc["results"])
        trimmed["selfcheck"]["full_file"] = "selfcheck_record.json"
        if len(json.dumps(trimmed, ensure_ascii=False, indent=2).encode("utf-8")) <= cap:
            return trimmed

    # 0.5 Offload per-mark data_mark/error_bar content_map rows to content_map.json first
    # so schematic groups/nodes/edges, full 6-key compliance_checks, and top-level sources stay 100% intact.
    cm_val = trimmed.get("content_map")
    if isinstance(cm_val, list):
        core_cm = [
            r for r in cm_val
            if not (isinstance(r, dict) and r.get("kind") in ("data_mark", "error_bar"))
        ]
        if len(core_cm) < len(cm_val):
            trimmed["content_map"] = core_cm
            trimmed.setdefault("_truncated", {})["content_map"] = {
                "shown": len(core_cm),
                "total": len(cm_val),
                "full_file": "content_map.json",
                "offloaded_kinds": ["data_mark", "error_bar"],
            }
            if len(json.dumps(trimmed, ensure_ascii=False, indent=2).encode("utf-8")) <= cap:
                return trimmed

    # 0.7 Slim duplicate sentence previews inside content_map (full text stays in sources/content_map.json/REPORT.md)
    lv_cm = trimmed.get("content_map")
    if isinstance(lv_cm, list):
        for it in lv_cm:
            if isinstance(it, dict):
                tv = it.get("sentence")
                if isinstance(tv, str) and len(tv) > 100:
                    it["sentence"] = tv[:97] + "..."
    if len(json.dumps(trimmed, ensure_ascii=False, indent=2).encode("utf-8")) <= cap:
        return trimmed
    # 0.8 Try compact multi-line indent=1 BEFORE slicing content_map to 12 (keeps full rows + multi-line readability)
    if len(json.dumps(trimmed, ensure_ascii=False, indent=1).encode("utf-8")) <= cap:
        return trimmed

    def _stratified_cm_slice(rows: list[Any], limit: int) -> list[Any]:
        """Keep v2-patched rows first, then balanced edges/groups/nodes so patched elements & edges are NEVER wiped."""
        if len(rows) <= limit:
            return rows
        patched = [r for r in rows if isinstance(r, dict) and ("patched" in str(r.get("status", "")).lower() or "changed" in str(r.get("status", "")).lower() or str(r.get("version", "")).lower().startswith("v2"))]
        rest = [r for r in rows if r not in patched]
        if len(patched) >= limit:
            return patched[:limit]
        rem = limit - len(patched)
        edges = [r for r in rest if isinstance(r, dict) and r.get("kind") in ("edge", "relation")]
        others = [r for r in rest if not (isinstance(r, dict) and r.get("kind") in ("edge", "relation"))]
        if not edges:
            return patched + rest[:rem]
        keep_e = min(len(edges), max(4 if rem >= 8 else 2, rem // 2))
        keep_o = max(0, rem - keep_e)
        return patched + others[:keep_o] + edges[:keep_e]

    # 1. Trim bulky list fields progressively (24 -> 12) while preserving 100% full-schema compliance_checks (D62) & compact sources
    cm_v = trimmed.get("content_map")
    if isinstance(cm_v, list) and len(cm_v) > 24:
        tot_cm = trimmed.get("_truncated", {}).get("content_map", {}).get("total", len(cm_v))
        trimmed["content_map"] = _stratified_cm_slice(cm_v, 24)
        trimmed.setdefault("_truncated", {})["content_map"] = {"shown": len(trimmed["content_map"]), "total": tot_cm, "full_file": "content_map.json"}
        if len(json.dumps(trimmed, ensure_ascii=False, indent=1).encode("utf-8")) <= cap:
            return trimmed

    trim_targets = (
        ("content_map", "content_map.json", 12),
        ("sources", "REPORT.md", 12),
        ("build_history", "REPORT.md", 6),
        ("change_records", "edit_record.json", 10),
        ("human_confirmation", "REPORT.md", 10),
    )
    for key, ptr, head_n in trim_targets:
        val = trimmed.get(key)
        if isinstance(val, list) and len(val) > head_n:
            if key == "sources" and len(json.dumps(val, ensure_ascii=False).encode("utf-8")) <= 1200:
                continue
            total_prev = trimmed.get("_truncated", {}).get(key, {}).get("total", len(val))
            trimmed[key] = _stratified_cm_slice(val, head_n) if key == "content_map" else val[:head_n]
            trimmed.setdefault("_truncated", {})[key] = {
                "shown": len(trimmed[key]),
                "total": total_prev,
                "full_file": ptr,
            }
            if len(json.dumps(trimmed, ensure_ascii=False, indent=1).encode("utf-8")) <= cap:
                return trimmed

    # 1.5 Try compact JSON before slicing compact sources or slashing lists down to 4 entries
    if len(json.dumps(trimmed, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= cap:
        return trimmed

    # 2. Further trim non-check lists down to 4 entries before ever touching compliance_checks
    for key, ptr, _ in trim_targets:
        val = trimmed.get(key)
        if isinstance(val, list) and len(val) > 4:
            if key == "sources" and len(json.dumps(val, ensure_ascii=False).encode("utf-8")) <= 1200:
                continue
            total = trimmed.get("_truncated", {}).get(key, {}).get("total", len(val))
            trimmed[key] = _stratified_cm_slice(val, 4) if key == "content_map" else val[:4]
            trimmed.setdefault("_truncated", {})[key] = {
                "shown": len(trimmed[key]),
                "total": total,
                "full_file": ptr,
            }
            if len(json.dumps(trimmed, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= cap:
                return trimmed

    # 3. Only trim compliance_checks if STILL over cap after trimming all non-check lists (keep full 6-key schema)
    cc = trimmed.get("compliance_checks")
    if isinstance(cc, list) and len(cc) > 22:
        trimmed["compliance_checks"] = _prioritize_checks(cc, 22)
        trimmed["check_summary"] = {
            "pass": sum(1 for c in cc if isinstance(c, dict) and c.get("verdict") == "pass"),
            "warn": sum(1 for c in cc if isinstance(c, dict) and c.get("verdict") == "warn"),
            "fail": sum(1 for c in cc if isinstance(c, dict) and c.get("verdict") == "fail"),
            "not_run": sum(1 for c in cc if isinstance(c, dict) and c.get("verdict") == "not_run"),
            "failed_ids": [c.get("id") for c in cc if isinstance(c, dict) and c.get("verdict") == "fail"],
            "warn_ids": [c.get("id") for c in cc if isinstance(c, dict) and c.get("verdict") == "warn"],
        }
        trimmed.setdefault("_truncated", {})["compliance_checks"] = {
            "shown": len(trimmed["compliance_checks"]),
            "total": len(cc),
            "full_file": "compliance_report.json",
        }
        if len(json.dumps(trimmed, ensure_ascii=False, indent=2).encode("utf-8")) <= cap:
            return trimmed

    # 4. Switch to compact JSON formatting if still above cap
    encoded_compact = json.dumps(trimmed, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded_compact) <= cap:
        return trimmed

    if isinstance(trimmed.get("compliance_checks"), list) and len(trimmed["compliance_checks"]) > 6:
        total_cc = trimmed.get("_truncated", {}).get("compliance_checks", {}).get("total", len(trimmed["compliance_checks"]))
        trimmed["compliance_checks"] = _prioritize_checks(trimmed["compliance_checks"], 6)
        trimmed.setdefault("_truncated", {})["compliance_checks"] = {
            "shown": len(trimmed["compliance_checks"]),
            "total": total_cc,
            "full_file": "compliance_report.json",
        }
    return trimmed


def _sanitize_json_val(v: Any) -> Any:
    if isinstance(v, float):
        return None if (math.isnan(v) or math.isinf(v)) else v
    if isinstance(v, dict):
        return {k: _sanitize_json_val(val) for k, val in v.items()}
    if isinstance(v, list):
        return [_sanitize_json_val(x) for x in v]
    return v


def write_result_json(
    out_path: Path,
    payload: dict[str, Any],
    contract: CaseContract,
    max_bytes: int = MAX_RESULT_BYTES,
) -> Path:
    """Atomically write UTF-8 result.json conforming to contract and <= 32 KB cap."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    full_obj = _sanitize_json_val(_ensure_contract_fields(payload, contract, out_path.parent))
    bounded = _trim_to_size_cap(full_obj, max_bytes=max_bytes)

    raw_pretty = json.dumps(bounded, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if len(raw_pretty.encode("utf-8")) <= max_bytes:
        text = raw_pretty
    else:
        raw_ind1 = json.dumps(bounded, ensure_ascii=False, indent=1, allow_nan=False) + "\n"
        if len(raw_ind1.encode("utf-8")) <= max_bytes:
            text = raw_ind1
        else:
            text = json.dumps(bounded, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"

    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp_path.write_bytes(text.encode("utf-8"))
    os.replace(tmp_path, out_path)
    return out_path
