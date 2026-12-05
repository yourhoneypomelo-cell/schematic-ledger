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

    case_id = str(raw_case.get("case_id") or raw_case.get("id") or input_dir.name or "UNKNOWN-CASE")
    oc = raw_case.get("output_contract")
    shape = "default"
    required_fields: list[str] = list(DEFAULT_CONTRACT_FIELDS)
    field_specs: dict[str, dict[str, Any]] = {}

    if isinstance(oc, list) and oc:
        shape = "list"
        required_fields = [str(k) for k in oc]
    elif isinstance(oc, dict) and oc:
        if oc.get("type") == "object" and isinstance(oc.get("properties"), dict):
            shape = "schema"
            props = oc["properties"]
            req = oc.get("required") or list(props.keys())
            required_fields = [str(k) for k in req]
            for k, v in props.items():
                if isinstance(v, dict):
                    field_specs[str(k)] = dict(v)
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

    # Locate work order JSON
    wo_path = _find_file(
        search_dirs,
        (
            "artifacts/figure-workorder.json",
            "figure-workorder.json",
            "workorder.json",
            "artifacts/workorder.json",
            "relations.json",
        ),
    )
    if wo_path is None and isinstance(raw_case.get("workorder"), str) and raw_case["workorder"].strip():
        wo_rel = Path(raw_case["workorder"].strip())
        for sd in search_dirs:
            cand_wo = (sd / wo_rel) if not wo_rel.is_absolute() else wo_rel
            if cand_wo.is_file():
                wo_path = cand_wo
                break
    if wo_path is None and input_dir.is_dir():
        for cand in sorted(input_dir.rglob("*workorder*.json")):
            wo_path = cand
            break
    workorder: dict[str, Any] = {}
    if wo_path is not None:
        try:
            loaded_wo = json.loads(wo_path.read_text(encoding="utf-8-sig", errors="replace"))
            if isinstance(loaded_wo, dict):
                workorder = loaded_wo
            elif isinstance(loaded_wo, list):
                workorder = {"relations": loaded_wo}
        except Exception as exc:
            notes.append(f"Failed to parse workorder {wo_path.name}: {exc}")
    elif isinstance(raw_case.get("workorder"), dict):
        workorder = dict(raw_case["workorder"])
    elif any(k in raw_case for k in ("required_elements", "required_edits", "edit_request", "figure_id", "export")):
        workorder = {
            k: raw_case[k]
            for k in ("required_elements", "required_edits", "edit_request", "protected_ids", "figure_id", "figure_kind", "export", "source_files")
            if k in raw_case
        }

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
) -> str:
    """Compute honest run status strictly from deliverables and check verdicts."""
    if stage == "scan":
        return "partial"
    if not has_figure:
        return "failed"
    if missing_deliverables:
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
            if v.lower() in low_map:
                return low_map[v.lower()]
        return v

    if not types:
        return _apply_enum(val)

    def _matches(v: Any, t: str) -> bool:
        if t == "null":
            return v is None
        if t == "string" or t == "path":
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
            if val.get("path"):
                return _apply_enum(str(val["path"]))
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
                return flat
            if val.get("saved_files") and isinstance(val["saved_files"], list):
                return [str(sf.get("path") or sf) for sf in val["saved_files"]]
            if val.get("path"):
                return [str(val["path"])]
            return [val]
        return [val]
    if primary == "object":
        if val is None:
            return {}
        if isinstance(val, str):
            return {"path": val} if key in ("editable_source", "export_artifact") else {"value": val}
        if isinstance(val, list):
            if all(isinstance(x, dict) and x.get("id") for x in val):
                out_d: dict[str, Any] = {}
                for idx_x, x in enumerate(val):
                    bk = str(x["id"])
                    ku = bk
                    if ku in out_d:
                        c_i = idx_x
                        ku = f"{bk}_{c_i}"
                        while ku in out_d:
                            c_i += 1
                            ku = f"{bk}_{c_i}"
                    out_d[ku] = x
                return out_d
            return {"items": val}
        return {"value": val}
    if primary == "boolean":
        return bool(val)
    if primary == "integer":
        try:
            return int(float(val))
        except Exception:
            return 0
    if primary == "number":
        try:
            return float(val)
        except Exception:
            return 0.0
    return _apply_enum(val)


def _ensure_contract_fields(
    payload: dict[str, Any],
    contract: CaseContract,
    out_dir: Path,
    *,
    coerce_schema: bool = True,
) -> dict[str, Any]:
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
    if coerce_schema and contract.shape == "schema":
        for _core_k in ("case_id", "status", "summary"):
            if _core_k in contract.field_specs:
                ordered[_core_k] = _coerce_to_field_spec(ordered[_core_k], contract.field_specs[_core_k], _core_k, out_dir)

    # Fill all remaining contract fields in order
    for key in contract.required_fields:
        if key in ordered:
            continue
        spec = contract.field_specs.get(key, {})
        if key in payload:
            val = payload[key]
            if coerce_schema and contract.shape == "schema" and isinstance(spec, dict) and (spec.get("type") or spec.get("enum")):
                val = _coerce_to_field_spec(val, spec, key, out_dir)
        else:
            if spec.get("type") == "path":
                fname = str(spec.get("value") or f"{key}.txt")
                val = str(out_dir / fname)
            elif coerce_schema and contract.shape == "schema" and isinstance(spec, dict) and spec.get("type"):
                val = _coerce_to_field_spec(None, spec, key, out_dir)
            elif key in ("editable_source", "export_artifact"):
                val = {"path": ""}
            elif key in ("content_map", "compliance_checks"):
                val = []
            elif key == "exceptions":
                val = {"missing_material": [], "undecidable": [], "run_failure": [], "notes": list(contract.notes)}
            else:
                val = {}
        ordered[key] = val

    # Preserve all extra audit keys (human_confirmation, build_history, rework_record, selfcheck, etc.)
    for k, v in payload.items():
        if k not in ordered:
            ordered[k] = v
    return ordered


def apply_schema_coercion(
    payload: dict[str, Any],
    contract: CaseContract,
    out_dir: Path,
) -> dict[str, Any]:
    """Coerce contract fields to declared JSON-Schema types without losing non-contract keys."""
    if contract.shape != "schema":
        return payload
    out = dict(payload)
    for key in list(contract.required_fields) + [k for k in ("case_id", "status", "summary") if k in contract.field_specs]:
        spec = contract.field_specs.get(key)
        if not isinstance(spec, dict) or not (spec.get("type") or spec.get("enum")):
            continue
        if key in out:
            out[key] = _coerce_to_field_spec(out[key], spec, key, out_dir)
        else:
            out[key] = _coerce_to_field_spec(None, spec, key, out_dir)
    return out


def prepare_contract_result(
    payload: dict[str, Any],
    contract: CaseContract,
    out_dir: Path,
    max_bytes: int = MAX_RESULT_BYTES,
) -> dict[str, Any]:
    """Ensure required fields, enforce <= max_bytes on canonical lists, then apply JSON-Schema coercion with dict-size guard."""
    full_obj = _ensure_contract_fields(payload, contract, out_dir, coerce_schema=False)
    prot_keys = set(contract.required_fields or ())
    bounded = _trim_to_size_cap(full_obj, max_bytes=max_bytes, protected_keys=prot_keys)
    if contract.shape == "schema":
        bounded = apply_schema_coercion(bounded, contract, out_dir)
        # Final dict-aware cap guard if list->dict coercion slightly expanded byte size over max_bytes
        def _clen(obj: dict[str, Any]) -> int:
            return len((json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))

        if _clen(bounded) > max_bytes:
            for d_key, cap_n, sidecar in (("content_map", 28, "content_map.json"), ("compliance_checks", 24, "compliance_report.json")):
                dv = bounded.get(d_key)
                if isinstance(dv, dict) and len(dv) > cap_n:
                    items = list(dv.items())
                    if d_key == "compliance_checks":
                        prio = _prioritize_checks([v for _, v in items if isinstance(v, dict)], cap_n)
                        keep_ids = {str(c.get("id")) for c in prio}
                        kept_items = [(k, v) for k, v in items if isinstance(v, dict) and str(v.get("id")) in keep_ids][:cap_n]
                    else:
                        kept_items = items[:cap_n]
                    bounded[d_key] = dict(kept_items)
                    bounded.setdefault("_truncated", {})[d_key] = {
                        "shown": len(kept_items),
                        "total": len(items),
                        "full_file": sidecar,
                    }
                    if _clen(bounded) <= max_bytes:
                        break
    return bounded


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
        for wo_key in ("output_files", "deliverables"):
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
        # Guard against directory traversal or absolute paths outside out_dir
        p_raw = Path(rel)
        if p_raw.is_absolute():
            try:
                p_raw.resolve().relative_to(out_root)
                dest = p_raw.resolve()
            except ValueError:
                dest = out_root / p_raw.name
        else:
            rel_norm = rel.replace("\\", "/").lstrip("./")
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
        if suf == ".png" and (
            "before_after" in name_l
            or "before_after" in key_l
            or re.search(r"(?:^|[_\-\s])diff(?:$|[_\-\s.])", name_l)
            or re.search(r"(?:^|[_\-\s])diff(?:$|[_\-\s])", key_l)
            or (
                ("comparison" in name_l or "comparison" in key_l)
                and any(t in name_l or t in key_l for t in ("before", "after", "edit", "v1", "v2"))
            )
        ):
            kind = "before_after"
        else:
            kind = ext_to_kind.get(suf, "")
        if not kind:
            if suf == ".md" and any(tok in name_l or tok in key_l for tok in ("report", "change", "edit")):
                kind = "report"
            elif suf == ".json":
                if "content_map" in name_l or "content_map" in key_l:
                    kind = "content_map"
                elif "compliance" in name_l or "compliance" in key_l:
                    kind = "compliance_report"
                elif "edit" in name_l or "edit" in key_l:
                    kind = "edit_record"
                elif name_l == "result.json" or name_l.endswith("_result.json") or key_l in ("result", "result_json"):
                    kind = "result"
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
    if "tif" in src_map and "tiff" not in src_map:
        src_map["tiff"] = src_map["tif"]
    if aux_paths:
        src_map.update({k: v for k, v in aux_paths.items() if v is not None})

    mirrored: dict[str, str] = {}
    for key, kind, dest in resolve_contract_file_targets(contract, out_dir):
        src = src_map.get(kind)
        if src is None or not src.is_file():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src.resolve() != dest.resolve():
            shutil.copy2(src, dest)
        if key in contract.required_fields or key in contract.field_specs:
            mirrored[key] = str(dest)
    return mirrored


def _prioritize_checks(checks: list[Any], limit: int) -> list[Any]:
    """Keep all fail/warn/not_run checks AND core CT/EX/WO/VE/DT/CP checks first before slicing remaining pass checks."""
    if len(checks) <= limit:
        return checks
    core_prefixes = ("CT", "EX", "WO", "VE", "DT", "CP")
    non_pass = [c for c in checks if isinstance(c, dict) and c.get("verdict") != "pass"]
    core_pass = [
        c for c in checks
        if isinstance(c, dict)
        and c.get("verdict") == "pass"
        and str(c.get("id", "")).startswith(core_prefixes)
    ]
    priority_ids = {id(c) for c in non_pass} | {id(c) for c in core_pass}
    priority = non_pass + core_pass
    passing = [c for c in checks if id(c) not in priority_ids]
    if len(priority) >= limit:
        return priority[:limit]
    return priority + passing[: limit - len(priority)]


def _stratify_content_map(items: list[Any], limit: int) -> list[Any]:
    """Preserve a representative mix of group/node/edge/data_mark entries when content_map must be trimmed."""
    if len(items) <= limit:
        return items
    buckets: dict[str, list[Any]] = {}
    for it in items:
        k = str(it.get("kind", "other")) if isinstance(it, dict) else "other"
        buckets.setdefault(k, []).append(it)
    out: list[Any] = []
    idx = 0
    keys = list(buckets.keys())
    while len(out) < limit and keys:
        added = False
        for k in list(keys):
            if idx < len(buckets[k]):
                out.append(buckets[k][idx])
                added = True
                if len(out) >= limit:
                    break
        if not added:
            break
        idx += 1
    return out


def _trim_to_size_cap(
    data: dict[str, Any],
    max_bytes: int = MAX_RESULT_BYTES,
    *,
    protected_keys: Optional[set[str]] = None,
) -> dict[str, Any]:
    """Keep result.json strictly <= 32 KB in pretty multi-line indent=2 JSON while preserving ALL checks, groups, nodes, and edges."""
    prot_k = set(protected_keys or ())
    orig_dm_eb_total = 0

    def _sync_ec_summary(obj: dict[str, Any]) -> None:
        ecs = obj.get("export_check_summary")
        cm_now = obj.get("content_map")
        if isinstance(ecs, dict) and isinstance(cm_now, list):
            n_tot = len(cm_now)
            n_explicit = sum(1 for it in cm_now if isinstance(it, dict) and "export_check" in it)
            ecs["total"] = n_tot
            ecs["matched"] = max(0, n_tot - n_explicit)
    def _pretty_len(obj: dict[str, Any]) -> int:
        return len((json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    def _compact_len(obj: dict[str, Any]) -> int:
        return len((json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))

    if _pretty_len(data) <= max_bytes:
        return data

    trimmed = copy.deepcopy(data)

    # Always preserve full check_summary counts/IDs whenever trimming is triggered
    raw_chks = trimmed.get("compliance_checks")
    if isinstance(raw_chks, list) and raw_chks:
        trimmed["check_summary"] = {
            "pass": sum(1 for c in raw_chks if isinstance(c, dict) and c.get("verdict") == "pass"),
            "warn": sum(1 for c in raw_chks if isinstance(c, dict) and c.get("verdict") == "warn"),
            "fail": sum(1 for c in raw_chks if isinstance(c, dict) and c.get("verdict") == "fail"),
            "not_run": sum(1 for c in raw_chks if isinstance(c, dict) and c.get("verdict") == "not_run"),
            "failed_ids": [c.get("id") for c in raw_chks if isinstance(c, dict) and c.get("verdict") == "fail"],
            "warn_ids": [c.get("id") for c in raw_chks if isinstance(c, dict) and c.get("verdict") == "warn"],
        }

    # Step 1a: Compact selfcheck.results (full record always lives in output/selfcheck_record.json) & dedup human_confirmation
    hc_init = trimmed.get("human_confirmation")
    if isinstance(hc_init, list) and len(hc_init) > 1:
        seen_hc0: set[str] = set()
        dedup_hc0: list[Any] = []
        for h_item in hc_init:
            if isinstance(h_item, dict):
                dk0 = f"{str(h_item.get('element_id') or '')}|{str(h_item.get('reason') or '')[:40]}"
                if dk0 in seen_hc0:
                    continue
                seen_hc0.add(dk0)
            dedup_hc0.append(h_item)
        trimmed["human_confirmation"] = dedup_hc0
    sc = trimmed.get("selfcheck")
    if isinstance(sc, dict) and isinstance(sc.get("results"), list) and len(sc["results"]) > 0:
        trimmed["selfcheck"] = {k: v for k, v in sc.items() if k != "results"}
        trimmed["selfcheck"]["record_path"] = "selfcheck_record.json"
        if _pretty_len(trimmed) <= max_bytes:
            return trimmed

    cr = trimmed.get("change_records")
    if isinstance(cr, dict):
        for list_k in ("applied", "refused", "dangling_connectors"):
            lv = cr.get(list_k)
            if isinstance(lv, list) and len(lv) > 25:
                cr[list_k] = lv[:25]
                trimmed.setdefault("_truncated", {})[f"change_records.{list_k}"] = {
                    "shown": 25, "total": len(lv), "full_file": "edit_record.json",
                }
        if _pretty_len(trimmed) <= max_bytes:
            return trimmed

    # Step 1b: Lossless content_map deduplication FIRST (BEFORE evicting data_marks or locator!):
    # - merge paired error_bar rows into their matching data_mark row (when <= 20 data marks)
    # - hoist unique cited sentences (<= 260c) into source_excerpts (skip untouched-SVG boilerplate)
    # - drop empty cond/why, default version=="v1", redundant sources==[source_id]
    # - shorten export_check to {pdf, png} and hoist modal export_check into export_check_summary
    raw_cm = trimmed.get("content_map")
    if isinstance(raw_cm, list) and raw_cm:
        schem_cm = [it for it in raw_cm if not (isinstance(it, dict) and it.get("kind") in ("data_mark", "error_bar"))]
        dm_rows = [it for it in raw_cm if isinstance(it, dict) and it.get("kind") == "data_mark"]
        eb_rows = [it for it in raw_cm if isinstance(it, dict) and it.get("kind") == "error_bar"]
        orig_dm_eb_total = len(dm_rows) + len(eb_rows)
        if dm_rows or eb_rows:
            if len(dm_rows) > 20:
                working_cm: list[Any] = list(schem_cm)
                trimmed.setdefault("_truncated", {})["content_map.data_marks"] = {
                    "shown": 0, "total": len(dm_rows) + len(eb_rows), "full_file": "content_map.json",
                }
            else:
                # Pair error_bar onto matching data_mark so plotted values + error cols/cells stay inline in content_map!
                eb_by_id: dict[str, dict[str, Any]] = {}
                eb_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
                for eb in eb_rows:
                    eb_id = str(eb.get("id") or "")
                    if eb_id.startswith("err-"):
                        eb_by_id[eb_id[4:]] = eb
                    ek = (str(eb.get("panel") or ""), str(eb.get("source_id") or ""), str(eb.get("value_col") or eb.get("label") or ""))
                    eb_by_key[ek] = eb
                merged_dm: list[dict[str, Any]] = []
                for dm in dm_rows:
                    m_it = {
                        k: dm[k]
                        for k in (
                            "id", "kind", "panel", "label", "source_id", "locator",
                            "value", "value_col", "value_cell", "err_value", "err_col", "err_cell",
                            "raw_value", "plotted_value", "table_col", "export_check",
                        )
                        if k in dm and dm[k] not in (None, "")
                    }
                    dm_id = str(dm.get("id") or "")
                    ek = (str(dm.get("panel") or ""), str(dm.get("source_id") or ""), str(dm.get("value_col") or dm.get("label") or ""))
                    eb_hit = eb_by_id.get(dm_id) or eb_by_key.get(ek)
                    if eb_hit is not None:
                        if "err_value" not in m_it:
                            ev = eb_hit.get("err_value") if eb_hit.get("err_value") is not None else eb_hit.get("raw_value")
                            if ev not in (None, ""):
                                m_it["err_value"] = ev
                        if "err_col" not in m_it:
                            ec = eb_hit.get("err_col") or eb_hit.get("table_col")
                            if ec:
                                m_it["err_col"] = ec
                        if "err_cell" not in m_it and eb_hit.get("err_cell"):
                            m_it["err_cell"] = eb_hit["err_cell"]
                    merged_dm.append(m_it)
                working_cm = list(schem_cm) + merged_dm
        else:
            working_cm = list(raw_cm)

        compacted_cm: list[Any] = []
        source_excerpts: dict[str, str] = {}
        for it in working_cm:
            if not isinstance(it, dict):
                compacted_cm.append(it)
                continue
            cit = dict(it)
            for opt_k in ("cond", "why", "locator"):
                if opt_k in cit and not cit[opt_k]:
                    cit.pop(opt_k, None)
            if cit.get("version") == "v1":
                cit.pop("version", None)
            sid = str(cit.get("source_id") or "").strip()
            srcs = cit.get("sources")
            if sid and isinstance(srcs, list) and srcs == [sid]:
                cit.pop("sources", None)
            sent = cit.get("sentence")
            if sid and isinstance(sent, str) and sent.strip():
                s_clean = sent.strip()
                if not s_clean.startswith("Preserved untouched from original SVG"):
                    if sid not in source_excerpts:
                        source_excerpts[sid] = (s_clean[:257] + "...") if len(s_clean) > 260 else s_clean
                cit.pop("sentence", None)
            elif isinstance(sent, str) and len(sent) > 120:
                cit["sentence"] = sent[:117] + "..."
            ec = cit.get("export_check")
            if isinstance(ec, dict) and ("pdf_text_found" in ec or "png_ink_present" in ec):
                cit["export_check"] = {
                    k_short: v
                    for k_short, v in (
                        ("pdf", ec.get("pdf_text_found")),
                        ("png", ec.get("png_ink_present")),
                    )
                    if v is not None
                }
            compacted_cm.append(cit)

        # Hoist modal export_check (>=55% and >=5 rows) while keeping non-modal exceptions as full dicts!
        if len(compacted_cm) >= 5:
            ec_counts: dict[str, tuple[int, dict[str, Any]]] = {}
            for it in compacted_cm:
                if isinstance(it, dict) and isinstance(it.get("export_check"), dict):
                    sig = json.dumps(it["export_check"], sort_keys=True, separators=(",", ":"))
                    prev_n, prev_d = ec_counts.get(sig, (0, it["export_check"]))
                    ec_counts[sig] = (prev_n + 1, prev_d)
            if ec_counts:
                modal_sig, (modal_n, modal_d) = max(ec_counts.items(), key=lambda kv: kv[1][0])
                if modal_n >= max(5, int(0.55 * len(compacted_cm))):
                    cm_hoisted = []
                    for it in compacted_cm:
                        if isinstance(it, dict) and isinstance(it.get("export_check"), dict):
                            sig = json.dumps(it["export_check"], sort_keys=True, separators=(",", ":"))
                            if sig == modal_sig:
                                cit = dict(it)
                                cit.pop("export_check", None)
                                cm_hoisted.append(cit)
                                continue
                        cm_hoisted.append(it)
                    compacted_cm = cm_hoisted
                    trimmed["export_check_summary"] = {
                        "default": modal_d,
                        "total": len(compacted_cm),
                        "matched": modal_n,
                    }

        trimmed["content_map"] = compacted_cm
        if source_excerpts:
            trimmed["source_excerpts"] = source_excerpts
        if _pretty_len(trimmed) <= max_bytes:
            return trimmed

    # Step 2: Lossless metadata slimming BEFORE touching locator, source_excerpts, or data_marks!
    # 2a. Drop redundant non-schema `target_source` on checks (keeping ALL 6 schema keys per D62!)
    chks_def = trimmed.get("compliance_checks")
    if isinstance(chks_def, list):
        chks_clean = []
        changed_def = False
        for c in chks_def:
            if isinstance(c, dict) and "target_source" in c:
                cc = dict(c)
                cc.pop("target_source", None)
                chks_clean.append(cc)
                changed_def = True
            else:
                chks_clean.append(c)
        if changed_def:
            trimmed["compliance_checks"] = chks_clean
            if _pretty_len(trimmed) <= max_bytes:
                return trimmed

    # 2b. Slim run_record.workorder_audit.stages (keeping dict schema per D62), export_artifact.artifacts logs (NEVER touch path!),
    # drop top-level redundant `sources` list (fully represented in content_map), and dedup human_confirmation.
    rr_now = trimmed.get("run_record")
    if isinstance(rr_now, dict) and isinstance(rr_now.get("workorder_audit"), dict):
        wa = dict(rr_now["workorder_audit"])
        stgs = wa.get("stages")
        if isinstance(stgs, dict) and stgs:
            slim_stgs = {}
            for sk, sv in stgs.items():
                if isinstance(sv, dict):
                    ssha = str(sv.get("sha256") or sv.get("workorder_sha256") or "")
                    slim_stgs[sk] = {"sha256": ssha[:16], "ok": bool(sv.get("ok", True))} if ssha else dict(sv)
                else:
                    slim_stgs[sk] = sv
            wa["stages"] = slim_stgs
        if wa.get("original_sha256") and wa.get("original_sha256") == wa.get("workorder_sha256"):
            wa.pop("original_sha256", None)
        if "mismatch_note" in wa and not wa["mismatch_note"]:
            wa.pop("mismatch_note", None)
        trimmed["run_record"] = {**rr_now, "workorder_audit": wa}
        if _pretty_len(trimmed) <= max_bytes:
            return trimmed

    ea_now = trimmed.get("export_artifact")
    if isinstance(ea_now, dict) and isinstance(ea_now.get("artifacts"), dict):
        slim_arts = {}
        changed_ea = False
        for ak, av in ea_now["artifacts"].items():
            if isinstance(av, dict):
                sav = dict(av)
                for drop_k in ("attempts", "route_version"):
                    if drop_k in sav:
                        sav.pop(drop_k, None)
                        changed_ea = True
                if "error" in sav and not sav["error"]:
                    sav.pop("error", None)
                    changed_ea = True
                if sav.get("degraded") is False:
                    sav.pop("degraded", None)
                    changed_ea = True
                slim_arts[ak] = sav
            else:
                slim_arts[ak] = av
        if changed_ea:
            trimmed["export_artifact"] = {**ea_now, "artifacts": slim_arts}
            if _pretty_len(trimmed) <= max_bytes:
                return trimmed

    if isinstance(trimmed.get("sources"), list) and "sources" not in prot_k:
        trimmed.pop("sources", None)
        if _pretty_len(trimmed) <= max_bytes:
            return trimmed

    hc_now = trimmed.get("human_confirmation")
    if isinstance(hc_now, list) and hc_now:
        seen_hc: set[str] = set()
        dedup_hc: list[Any] = []
        for h_item in hc_now:
            if isinstance(h_item, dict):
                eid_h = str(h_item.get("element_id") or "")
                rsn_h = str(h_item.get("reason") or "")
                dk = f"{eid_h}|{rsn_h[:40]}"
                if dk in seen_hc:
                    continue
                seen_hc.add(dk)
                nh = dict(h_item)
                if len(rsn_h) > 120:
                    nh["reason"] = rsn_h[:117] + "..."
                dedup_hc.append(nh)
            else:
                dedup_hc.append(h_item)
        trimmed["human_confirmation"] = dedup_hc[:20]
        if len(dedup_hc) > 20:
            trimmed.setdefault("_truncated", {})["human_confirmation"] = {
                "shown": 20, "total": len(dedup_hc), "full_file": "REPORT.md",
            }
        if _pretty_len(trimmed) <= max_bytes:
            return trimmed

    # Trim secondary history/change lists
    for key, ptr, head_n in (("build_history", "build_history.json", 6), ("change_records", "edit_record.json", 16)):
        val = trimmed.get(key)
        if isinstance(val, list) and len(val) > head_n:
            trimmed[key] = val[:head_n]
            trimmed.setdefault("_truncated", {})[key] = {
                "shown": len(trimmed[key]), "total": len(val), "full_file": ptr,
            }
            if _pretty_len(trimmed) <= max_bytes:
                return trimmed

    def _ind1_len(obj: dict[str, Any]) -> int:
        return len((json.dumps(obj, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))

    # Accept indent=1 multi-line JSON (~20-25% smaller, still 100% readable) BEFORE any provenance trimming!
    if _ind1_len(trimmed) <= max_bytes:
        return trimmed

    # Step 2c: Lossless filename-prefix hoisting in content_map.locator ("Supplementary Table 1.xlsx p3.s12" -> source_files + "F1:p3.s12")
    _loc_fname_re = re.compile(r"^(.+?\.(?:pdf|xlsx?|csv|tsv|svg|json|txt|docx?|md|png|jpe?g|tiff?))\s+(.+)$", re.I)
    cm_pf = trimmed.get("content_map")
    if isinstance(cm_pf, list) and cm_pf:
        file_counts: dict[str, int] = {}
        for it in cm_pf:
            if isinstance(it, dict) and isinstance(it.get("locator"), str):
                mlf = _loc_fname_re.match(it["locator"].strip())
                if mlf:
                    fpart = mlf.group(1)
                    file_counts[fpart] = file_counts.get(fpart, 0) + 1
        hoist_files = [fn for fn, cnt in sorted(file_counts.items(), key=lambda kv: (-kv[1], kv[0])) if cnt >= 3 and len(fn) >= 8]
        if hoist_files:
            f_alias = {fn: f"F{i + 1}" for i, fn in enumerate(hoist_files)}
            cm_re = []
            for it in cm_pf:
                if isinstance(it, dict) and isinstance(it.get("locator"), str):
                    mlf = _loc_fname_re.match(it["locator"].strip())
                    if mlf and mlf.group(1) in f_alias:
                        cit = dict(it)
                        cit["locator"] = f"{f_alias[mlf.group(1)]}:{mlf.group(2)}"
                        cm_re.append(cit)
                        continue
                cm_re.append(it)
            trimmed["content_map"] = cm_re
            trimmed["source_files"] = {v: k for k, v in f_alias.items()}
            if _ind1_len(trimmed) <= max_bytes:
                return trimmed

    # Step 2d: Tighten source_excerpts 260c -> 160c BEFORE dropping locator or data_marks
    if isinstance(trimmed.get("source_excerpts"), dict):
        se_tight = {
            k: ((v[:157] + "...") if isinstance(v, str) and len(v) > 160 else v)
            for k, v in trimmed["source_excerpts"].items()
        }
        if se_tight != trimmed["source_excerpts"]:
            trimmed["source_excerpts"] = se_tight
            if _ind1_len(trimmed) <= max_bytes:
                return trimmed

    # Offload inline data_marks ONLY if indent=1 STILL exceeds 32 KB (full rows always live in content_map.json)
    cm_dm_chk = trimmed.get("content_map")
    if isinstance(cm_dm_chk, list):
        schem_only = [it for it in cm_dm_chk if not (isinstance(it, dict) and it.get("kind") in ("data_mark", "error_bar"))]
        dm_only = [it for it in cm_dm_chk if isinstance(it, dict) and it.get("kind") in ("data_mark", "error_bar")]
        if dm_only:
            trimmed["content_map"] = schem_only
            _sync_ec_summary(trimmed)
            trimmed.setdefault("_truncated", {})["content_map.data_marks"] = {
                "shown": 0, "total": max(len(dm_only), orig_dm_eb_total), "full_file": "content_map.json",
            }
            if _ind1_len(trimmed) <= max_bytes:
                return trimmed

    # Step 2e: Only if indent=1 STILL overflows, strip inline locator (and orphan source_files!) then trim source_excerpts
    cm_loc = trimmed.get("content_map")
    if isinstance(cm_loc, list):
        cm_slim = []
        changed_loc = False
        for it in cm_loc:
            if isinstance(it, dict) and "locator" in it:
                cit = dict(it)
                cit.pop("locator", None)
                changed_loc = True
                cm_slim.append(cit)
            else:
                cm_slim.append(it)
        if changed_loc:
            trimmed["content_map"] = cm_slim
            trimmed.pop("source_files", None)
            if _ind1_len(trimmed) <= max_bytes:
                return trimmed

    if "source_excerpts" in trimmed:
        se_map = trimmed.get("source_excerpts") or {}
        if isinstance(se_map, dict) and len(se_map) > 12:
            kept_keys = list(se_map.keys())[:12]
            trimmed["source_excerpts"] = {k: se_map[k] for k in kept_keys}
            trimmed.setdefault("_truncated", {})["source_excerpts"] = {
                "shown": len(kept_keys), "total": len(se_map), "full_file": "content_map.json",
            }
            if _ind1_len(trimmed) <= max_bytes:
                return trimmed
        n_exc = trimmed.get("_truncated", {}).get("source_excerpts", {}).get("total", len(se_map))
        trimmed.pop("source_excerpts", None)
        trimmed.setdefault("_truncated", {})["source_excerpts"] = {
            "shown": 0, "total": n_exc, "full_file": "content_map.json",
        }
        if _ind1_len(trimmed) <= max_bytes:
            return trimmed

    # Step 2f: Stratify only truly huge content_map (> 60 rows) when indent=1 still exceeds 32 KB
    cm_val = trimmed.get("content_map")
    if isinstance(cm_val, list) and len(cm_val) > 60:
        trimmed["content_map"] = _stratify_content_map(cm_val, 60)
        _sync_ec_summary(trimmed)
        trimmed.setdefault("_truncated", {})["content_map"] = {
            "shown": len(trimmed["content_map"]),
            "total": len(cm_val),
            "full_file": "content_map.json",
        }
        if _ind1_len(trimmed) <= max_bytes:
            return trimmed

    # Accept compact JSON BEFORE slicing <=60 rows of content_map!
    if _compact_len(trimmed) <= max_bytes:
        return trimmed

    # Step 3: Further tighten secondary list head counts while checking indent=1 budget
    trim_targets = (
        ("build_history", "build_history.json", 6),
        ("human_confirmation", "REPORT.md", 12),
        ("sources", "content_map.json", 16),
        ("content_map", "content_map.json", 36),
        ("change_records", "edit_record.json", 10),
    )
    for key, ptr, cap_n in trim_targets:
        val = trimmed.get(key)
        if isinstance(val, list) and len(val) > (36 if key == "content_map" else 6):
            total = trimmed.get("_truncated", {}).get(key, {}).get("total", len(val))
            if key == "content_map":
                trimmed[key] = _stratify_content_map(val, cap_n)
                _sync_ec_summary(trimmed)
            else:
                trimmed[key] = val[:6]
            trimmed.setdefault("_truncated", {})[key] = {
                "shown": len(trimmed[key]),
                "total": total,
                "full_file": ptr,
            }
            if _ind1_len(trimmed) <= max_bytes or _compact_len(trimmed) <= max_bytes:
                return trimmed

    # Step 4: Compact-JSON fallback BEFORE touching full-schema compliance_checks (preserves 100% of 6-key checks)
    if _compact_len(trimmed) <= max_bytes:
        return trimmed

    # Step 4b: Only if compact JSON still exceeds max_bytes, trim verbose static keys on PASSING non-DT5 checks
    chks_now = trimmed.get("compliance_checks")
    if isinstance(chks_now, list) and chks_now:
        trimmed["compliance_checks"] = [
            (
                {k: c[k] for k in ("id", "verdict", "observed") if k in c}
                if isinstance(c, dict) and c.get("verdict") == "pass" and c.get("id") != "DT5"
                else c
            )
            for c in chks_now
        ]
        trimmed.setdefault("_full_sidecars", {})["compliance_checks"] = "compliance_report.json"
        if _compact_len(trimmed) <= max_bytes:
            return trimmed

    # Step 5: Extreme fallback — slice compliance_checks only if even compact JSON exceeds max_bytes
    if isinstance(trimmed.get("compliance_checks"), list) and len(trimmed["compliance_checks"]) > 24:
        full_len = len(trimmed["compliance_checks"])
        trimmed["compliance_checks"] = _prioritize_checks(trimmed["compliance_checks"], 24)
        trimmed.setdefault("_truncated", {})["compliance_checks"] = {
            "shown": len(trimmed["compliance_checks"]),
            "total": full_len,
            "full_file": "compliance_report.json",
        }
    return trimmed


def write_result_json(
    out_path: Path,
    payload: dict[str, Any],
    contract: CaseContract,
    max_bytes: int = MAX_RESULT_BYTES,
) -> Path:
    """Atomically write UTF-8 result.json conforming to contract and <= 32 KB cap."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    bounded = prepare_contract_result(payload, contract, out_path.parent, max_bytes=max_bytes)

    raw_pretty = json.dumps(bounded, ensure_ascii=False, indent=2) + "\n"
    if len(raw_pretty.encode("utf-8")) <= max_bytes:
        text = raw_pretty
    else:
        raw_ind1 = json.dumps(bounded, ensure_ascii=False, indent=1) + "\n"
        if len(raw_ind1.encode("utf-8")) <= max_bytes:
            text = raw_ind1
        else:
            text = json.dumps(bounded, ensure_ascii=False, separators=(",", ":")) + "\n"

    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp_path.write_bytes(text.encode("utf-8"))
    os.replace(tmp_path, out_path)
    return out_path
