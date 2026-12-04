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

    # Fill all remaining contract fields in order
    for key in contract.required_fields:
        if key in ordered:
            continue
        if key in payload:
            val = payload[key]
        else:
            spec = contract.field_specs.get(key, {})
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
        ordered[key] = val

    # Preserve all extra audit keys (human_confirmation, build_history, rework_record, selfcheck, etc.)
    for k, v in payload.items():
        if k not in ordered:
            ordered[k] = v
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

    for wo_key in ("output_files", "deliverables"):
        wf = contract.workorder.get(wo_key)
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
            cand = (out_root / rel).resolve()
            try:
                cand.relative_to(out_root)
                dest = cand
            except ValueError:
                dest = out_root / p_raw.name

        suf = dest.suffix.lower()
        name_l = dest.name.lower()
        key_l = key.lower()
        if suf == ".png" and any(tok in name_l or tok in key_l for tok in ("before_after", "comparison", "diff")):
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
    """Keep all fail/warn/not_run checks AND CT1-CT3 contract checks first before slicing pass checks under size cap."""
    if len(checks) <= limit:
        return checks
    non_pass = [c for c in checks if isinstance(c, dict) and c.get("verdict") != "pass"]
    ct_pass = [
        c for c in checks
        if isinstance(c, dict) and c.get("verdict") == "pass" and str(c.get("id", "")) in ("CT1", "CT2", "CT3")
    ]
    priority = non_pass + ct_pass
    passing = [
        c for c in checks
        if not (isinstance(c, dict) and (c.get("verdict") != "pass" or str(c.get("id", "")) in ("CT1", "CT2", "CT3")))
    ]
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


def _trim_to_size_cap(data: dict[str, Any], max_bytes: int = MAX_RESULT_BYTES) -> dict[str, Any]:
    """Keep result.json strictly <= 32 KB while preserving ALL compliance_checks and key evidence as long as possible."""
    def _compact_len(obj: dict[str, Any]) -> int:
        return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    if len(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")) <= max_bytes:
        return data
    # Step 1: Compact JSON formatting FIRST before dropping ANY entries (recovers ~35-45% whitespace)
    if _compact_len(data) <= max_bytes:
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

    # Step 2: Compact bulky diagnostic sub-objects whose full records already live on disk
    sc = trimmed.get("selfcheck")
    if isinstance(sc, dict) and isinstance(sc.get("results"), list) and len(sc["results"]) > 0:
        trimmed["selfcheck"] = {
            k: v for k, v in sc.items() if k != "results"
        }
        trimmed["selfcheck"]["record_path"] = "selfcheck_record.json"
        if _compact_len(trimmed) <= max_bytes:
            return trimmed

    cr = trimmed.get("change_records")
    if isinstance(cr, dict):
        for list_k in ("applied", "refused", "dangling_connectors"):
            lv = cr.get(list_k)
            if isinstance(lv, list) and len(lv) > 8:
                cr[list_k] = lv[:8]
                trimmed.setdefault("_truncated", {})[f"change_records.{list_k}"] = {
                    "shown": 8, "total": len(lv), "full_file": "edit_record.json",
                }
        if _compact_len(trimmed) <= max_bytes:
            return trimmed

    # Step 3: Trim secondary lists first, then content_map (stratified), keeping compliance_checks whole as long as possible
    trim_targets = (
        ("build_history", "build_history.json", 6),
        ("human_confirmation", "REPORT.md", 10),
        ("sources", "evidence_units.json", 16),
        ("content_map", "content_map.json", 16),
        ("compliance_checks", "compliance_report.json", 32),
        ("change_records", "edit_record.json", 10),
    )
    for key, ptr, head_n in trim_targets:
        val = trimmed.get(key)
        if isinstance(val, list) and len(val) > head_n:
            if key == "compliance_checks":
                trimmed[key] = _prioritize_checks(val, head_n)
                trimmed["check_summary"] = {
                    "pass": sum(1 for c in val if isinstance(c, dict) and c.get("verdict") == "pass"),
                    "warn": sum(1 for c in val if isinstance(c, dict) and c.get("verdict") == "warn"),
                    "fail": sum(1 for c in val if isinstance(c, dict) and c.get("verdict") == "fail"),
                    "not_run": sum(1 for c in val if isinstance(c, dict) and c.get("verdict") == "not_run"),
                    "failed_ids": [c.get("id") for c in val if isinstance(c, dict) and c.get("verdict") == "fail"],
                    "warn_ids": [c.get("id") for c in val if isinstance(c, dict) and c.get("verdict") == "warn"],
                }
            elif key == "content_map":
                trimmed[key] = _stratify_content_map(val, head_n)
            else:
                trimmed[key] = val[:head_n]
            trimmed.setdefault("_truncated", {})[key] = {
                "shown": len(trimmed[key]),
                "total": len(val),
                "full_file": ptr,
            }
            if _compact_len(trimmed) <= max_bytes:
                return trimmed

    # Step 4: Further tighten head counts if still above cap (still stratified & non-pass first)
    for key, ptr, _ in trim_targets:
        val = trimmed.get(key)
        if isinstance(val, list) and len(val) > 4:
            total = trimmed.get("_truncated", {}).get(key, {}).get("total", len(val))
            if key == "compliance_checks":
                trimmed[key] = _prioritize_checks(val, 10)
            elif key == "content_map":
                trimmed[key] = _stratify_content_map(val, 6)
            else:
                trimmed[key] = val[:4]
            trimmed.setdefault("_truncated", {})[key] = {
                "shown": len(trimmed[key]),
                "total": total,
                "full_file": ptr,
            }
            if _compact_len(trimmed) <= max_bytes:
                return trimmed

    # Step 5: Strip boilerplate fields from passing compliance_checks if STILL over cap
    if isinstance(trimmed.get("compliance_checks"), list) and _compact_len(trimmed) > max_bytes:
        trimmed["compliance_checks"] = [
            (
                {"id": c.get("id"), "verdict": c.get("verdict"), "observed": str(c.get("observed", ""))[:100]}
                if isinstance(c, dict) and c.get("verdict") == "pass"
                else c
            )
            for c in trimmed["compliance_checks"]
        ]
    return trimmed


def write_result_json(
    out_path: Path,
    payload: dict[str, Any],
    contract: CaseContract,
    max_bytes: int = MAX_RESULT_BYTES,
) -> Path:
    """Atomically write UTF-8 result.json conforming to contract and <= 32 KB cap."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    full_obj = _ensure_contract_fields(payload, contract, out_path.parent)
    bounded = _trim_to_size_cap(full_obj, max_bytes=max_bytes)

    raw_pretty = json.dumps(bounded, ensure_ascii=False, indent=2) + "\n"
    if len(raw_pretty.encode("utf-8")) <= max_bytes:
        text = raw_pretty
    else:
        text = json.dumps(bounded, ensure_ascii=False, separators=(",", ":")) + "\n"

    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp_path.write_bytes(text.encode("utf-8"))
    os.replace(tmp_path, out_path)
    return out_path
