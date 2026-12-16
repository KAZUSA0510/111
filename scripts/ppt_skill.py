#!/usr/bin/env python3
"""Evidence-linked academic PPT workflow.

Runtime helper for the paper-to-academic-ppt Skill.  It never infers scientific
facts; the agent supplies the slide plan and evidence ledger after reading the
actual sources.  Binary artifacts are runtime outputs, never Skill resources.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def zip_part_hashes(path: str | Path, prefixes: tuple[str, ...]) -> dict[str, str]:
    with zipfile.ZipFile(path) as archive:
        return {
            name: hashlib.sha256(archive.read(name)).hexdigest()
            for name in archive.namelist()
            if any(name.startswith(prefix) for prefix in prefixes) and not name.endswith("/")
        }


def read_json(path: str | Path) -> Any:
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: str | Path, value: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    temporary.replace(target)


def append_jsonl(path: str | Path, value: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(value, ensure_ascii=False) + "\n")


def run_command(command: list[str], timeout: int = 60) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return {
            "command": command,
            "returncode": completed.returncode,
            "stdout": completed.stdout[-8000:],
            "stderr": completed.stderr[-8000:],
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "command": command,
            "returncode": None,
            "stdout": (exc.stdout or "")[-8000:] if isinstance(exc.stdout, str) else "",
            "stderr": f"Timeout after {timeout} seconds",
            "timeout": True,
        }
    except OSError as exc:
        return {"command": command, "returncode": None, "stderr": str(exc)}


def require_tool(name: str) -> str:
    executable = shutil.which(name)
    if not executable:
        raise RuntimeError(f"Required executable not found: {name}")
    return executable


def require_pptx():
    try:
        import pptx  # type: ignore
        return pptx
    except ImportError as exc:
        raise RuntimeError(
            "python-pptx is unavailable. Install it in /app/work/pydeps if permitted, "
            "or use the environment's editable Office tool; do not claim deck success."
        ) from exc


def require_pillow():
    try:
        from PIL import Image  # type: ignore
        return Image
    except ImportError as exc:
        raise RuntimeError("Pillow is required for image cropping and preview sheets") from exc


def require_jsonschema():
    try:
        import jsonschema  # type: ignore
        return jsonschema
    except ImportError as exc:
        raise RuntimeError(
            "jsonschema is required for real output-contract and resource validation. "
            "Install it with the declared runtime dependencies; do not substitute a partial validator."
        ) from exc


def nested_value(data: Any, key: str) -> Any:
    if isinstance(data, dict):
        if key in data:
            return data[key]
        for value in data.values():
            found = nested_value(value, key)
            if found is not None:
                return found
    elif isinstance(data, list):
        for value in data:
            found = nested_value(value, key)
            if found is not None:
                return found
    return None


def infer_case_id(case: Any) -> str:
    if isinstance(case, dict):
        for key in ("case_id", "id", "input_id"):
            value = case.get(key)
            if isinstance(value, (str, int)) and str(value):
                return str(value)
    value = nested_value(case, "case_id")
    return str(value) if value is not None else "UNKNOWN_CASE_ID"


def contract_field_names(contract: Any) -> tuple[list[str], list[str]]:
    """Return (all declared fields, required fields) for common contract forms."""
    if isinstance(contract, list):
        names: list[str] = []
        required: list[str] = []
        for field in contract:
            if isinstance(field, str):
                names.append(field)
                required.append(field)
            elif isinstance(field, dict):
                name = field.get("name") or field.get("key") or field.get("id")
                if name:
                    names.append(str(name))
                    if field.get("required", True) is True:
                        required.append(str(name))
        return names, required
    if not isinstance(contract, dict):
        return [], []
    properties = contract.get("properties")
    required = contract.get("required", [])
    required_names = [str(x) for x in required] if isinstance(required, list) else []
    if isinstance(properties, dict):
        return [str(x) for x in properties], required_names
    fields = contract.get("fields")
    if isinstance(fields, list):
        names: list[str] = []
        required_from_fields: list[str] = []
        for field in fields:
            if isinstance(field, str):
                names.append(field)
            elif isinstance(field, dict):
                name = field.get("name") or field.get("key") or field.get("id")
                if name:
                    names.append(str(name))
                    if field.get("required") is True:
                        required_from_fields.append(str(name))
        return names, sorted(set(required_names + required_from_fields))
    if isinstance(fields, dict):
        return [str(x) for x in fields], required_names
    schema_keys = {"type", "description", "title", "$schema", "additionalProperties", "allOf", "anyOf", "oneOf", "$ref", "$defs", "definitions"}
    if not set(contract).intersection(schema_keys):
        return [str(x) for x in contract], required_names
    return [], required_names


def schema_property_names(schema: dict[str, Any], root: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    seen: set[int] = set()

    def resolve_local(reference: str) -> Any:
        if not reference.startswith("#/"):
            return None
        value: Any = root
        for token in reference[2:].split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            if not isinstance(value, dict) or token not in value:
                return None
            value = value[token]
        return value

    def visit(value: Any) -> None:
        if not isinstance(value, dict) or id(value) in seen:
            return
        seen.add(id(value))
        if isinstance(value.get("properties"), dict):
            names.update(str(name) for name in value["properties"])
        reference = value.get("$ref")
        if isinstance(reference, str):
            resolved = resolve_local(reference)
            if resolved is not None:
                visit(resolved)
        for keyword in ("allOf", "anyOf", "oneOf"):
            for subschema in value.get(keyword, []) or []:
                visit(subschema)

    visit(schema)
    return names


def contract_allows_generic_field(contract: Any, field: str) -> bool:
    """Avoid illegal generic properties under a strict or composed original contract."""
    if isinstance(contract, dict) and any(key in contract for key in ("allOf", "anyOf", "oneOf", "$ref")):
        if field in schema_property_names(contract, contract):
            return True
        # case_id is independently required by Harbor; other generic fields are
        # omitted unless a composed branch explicitly declares them.
        return field == "case_id"
    if isinstance(contract, dict) and isinstance(contract.get("properties"), dict):
        if field in contract["properties"]:
            return True
        if contract.get("additionalProperties") is False:
            return field == "case_id"
    return True


def validate_with_jsonschema(instance: Any, schema: Any, location: str) -> list[str]:
    jsonschema = require_jsonschema()
    if not isinstance(schema, dict):
        return []
    validator_class = jsonschema.validators.validator_for(schema)
    validator_class.check_schema(schema)
    validator = validator_class(schema)
    errors = []
    for error in sorted(validator.iter_errors(instance), key=lambda item: list(item.absolute_path)):
        path = "$" + "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in error.absolute_path)
        errors.append(f"{location}{path}: {error.message}")
    return errors


def schema_placeholder(schema: Any) -> Any:
    if not isinstance(schema, dict):
        return None
    if "default" in schema:
        return schema["default"]
    if "examples" in schema and isinstance(schema["examples"], list) and schema["examples"]:
        # Examples guide the agent but must not silently become real case facts.
        return None
    if "enum" in schema and isinstance(schema["enum"], list) and schema["enum"]:
        return None
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        properties = schema.get("properties", {})
        return {key: schema_placeholder(value) for key, value in properties.items()}
    if kind == "array":
        return []
    if kind == "boolean":
        return False
    return None


def tool_inventory() -> dict[str, Any]:
    tools: dict[str, Any] = {}
    for name in ("libreoffice", "soffice", "pdftotext", "pdfinfo", "pdftoppm", "fc-match"):
        executable = shutil.which(name)
        entry: dict[str, Any] = {"path": executable}
        if executable:
            command = [executable, "--version"]
            if name.startswith("pdf"):
                command = [executable, "-v"]
            elif name == "fc-match":
                command = [executable, "sans-serif"]
            result = run_command(command, timeout=10)
            entry["version_or_probe"] = (result.get("stdout") or result.get("stderr") or "").strip().splitlines()[:2]
            entry["returncode"] = result.get("returncode")
        tools[name] = entry
    for distribution in ("python-pptx", "Pillow", "jsonschema"):
        try:
            tools[distribution] = {"version": importlib.metadata.version(distribution)}
        except importlib.metadata.PackageNotFoundError:
            tools[distribution] = {"version": None}
    return tools


def pdf_metadata(path: Path) -> dict[str, Any]:
    executable = shutil.which("pdfinfo")
    metadata: dict[str, Any] = {"path": str(path), "sha256": sha256(path)}
    if not executable:
        metadata["status"] = "tool_unavailable"
        return metadata
    result = run_command([executable, str(path)], timeout=20)
    metadata["returncode"] = result.get("returncode")
    if result.get("returncode") == 0:
        for line in result["stdout"].splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                if key.strip() in {
                    "Title", "Author", "Creator", "Producer", "CreationDate", "ModDate",
                    "Pages", "Encrypted", "Page size", "PDF version", "Tagged",
                }:
                    metadata[key.strip()] = value.strip()
        metadata["status"] = "readable"
    else:
        metadata["status"] = "unreadable_or_encrypted"
        metadata["error"] = result.get("stderr", "")
    return metadata


def command_init(args: argparse.Namespace) -> int:
    input_dir = Path(args.input).resolve()
    work = Path(args.work).resolve()
    output = Path(args.output).resolve()
    work.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    (output / "previews").mkdir(exist_ok=True)

    case_path = input_dir / "case.json"
    case: Any = {}
    case_error = None
    if case_path.exists():
        try:
            case = read_json(case_path)
        except Exception as exc:  # initialization must honestly record malformed input
            case_error = str(exc)
    else:
        matches = sorted(input_dir.glob("**/case.json"))
        if matches:
            case_path = matches[0]
            case = read_json(case_path)
        else:
            case_error = "case.json not found"
    case_id = infer_case_id(case)

    files: list[dict[str, Any]] = []
    for path in sorted(input_dir.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        stat = path.stat()
        item: dict[str, Any] = {
            "path": str(path),
            "relative_path": str(path.relative_to(input_dir)),
            "suffix": path.suffix.lower(),
            "bytes": stat.st_size,
            "sha256": sha256(path),
        }
        if path.suffix.lower() == ".pdf":
            item["pdf"] = pdf_metadata(path)
        files.append(item)

    contract = nested_value(case, "output_contract")
    inventory = {
        "case_id": case_id,
        "created_at": utc_now(),
        "input_dir": str(input_dir),
        "case_path": str(case_path) if case_path else None,
        "case_read_error": case_error,
        "output_contract_present": contract is not None,
        "files": files,
        "tools": tool_inventory(),
    }
    write_json(work / "input_inventory.json", inventory)
    write_json(output / "sources.json", {
        "case_id": case_id,
        "created_at": utc_now(),
        "input_files": files,
        "note": "Hashes identify the actual runtime inputs; this is not a claim that every file was used as scientific evidence.",
    })
    write_json(work / "constraints.json", {
        "case_id": case_id,
        "source": str(input_dir / "task.md"),
        "audience": None,
        "language": None,
        "duration_minutes": None,
        "slide_count_exact": None,
        "slide_count_max": None,
        "required_slides_or_content": [],
        "source_deck_policy": None,
        "unresolved": ["Populate from the actual task.md and case.json before building the deck."],
    })

    result_path = output / "result.json"
    if not result_path.exists():
        all_fields, _ = contract_field_names(contract)
        result: dict[str, Any] = {}
        if isinstance(contract, dict) and isinstance(contract.get("properties"), dict):
            result = schema_placeholder(contract)
        else:
            for field in all_fields:
                result[field] = None
        generic_values = {
            "case_id": case_id,
            "status": "partial",
            "artifacts": {},
            "sources": [],
            "uncertainty": ["Initialization only; source reading, deck construction, and verification are not complete."],
            "changes": ["change_log.jsonl"],
        }
        for field, value in generic_values.items():
            if not contract_allows_generic_field(contract, field):
                continue
            if field == "case_id":
                result[field] = value
            elif field not in result:
                result[field] = value
            elif field == "status":
                status_schema = contract.get("properties", {}).get("status", {}) if isinstance(contract, dict) else {}
                allowed_statuses = status_schema.get("enum", []) if isinstance(status_schema, dict) else []
                if not allowed_statuses or "partial" in allowed_statuses:
                    result[field] = "partial"
            elif field == "uncertainty" and isinstance(result[field], list) and not result[field]:
                result[field] = value
        write_json(result_path, result)

    write_json(work / "budget.json", {
        "initialized_at_epoch": time.time(),
        "suggested_internal_deadline_epoch": time.time() + 840,
        "platform_execution_budget_seconds": 900,
        "reserved_finalization_seconds": 60,
        "model_request_soft_cap": 54,
        "platform_model_request_cap": 64,
        "maximum_render_cycles": 2,
        "note": "The Agent must still adapt to the actual platform deadline; this local checkpoint is not a scored timing claim."
    })
    write_json(output / "run_record.json", {
        "case_id": case_id,
        "status": "initialized",
        "started_at": utc_now(),
        "python": sys.version,
        "tools": inventory["tools"],
        "commands": [],
        "limitations": ["No presentation has been built or verified at initialization."],
    })
    append_jsonl(output / "change_log.jsonl", {
        "timestamp": utc_now(), "object": "runtime", "action": "initialize",
        "reason": "Create honest partial deliverables before source processing",
        "result": "input inventory, source hashes, constraints placeholder, and partial result written",
    })
    print(json.dumps({"status": "initialized", "case_id": case_id, "input_files": len(files), "work": str(work), "output": str(output)}, ensure_ascii=False))
    return 0


def inches(emu: Any) -> float | None:
    try:
        return round(float(emu) / 914400.0, 4)
    except (TypeError, ValueError):
        return None


def shape_record(shape: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "name": shape.name,
        "shape_type": str(shape.shape_type),
        "left_in": inches(shape.left),
        "top_in": inches(shape.top),
        "width_in": inches(shape.width),
        "height_in": inches(shape.height),
    }
    if getattr(shape, "is_placeholder", False):
        record["placeholder"] = {
            "idx": shape.placeholder_format.idx,
            "type": str(shape.placeholder_format.type),
        }
    if getattr(shape, "has_text_frame", False):
        record["text"] = shape.text[:1000]
    return record


def deck_title(slide: Any) -> str:
    try:
        if slide.shapes.title is not None:
            return slide.shapes.title.text.strip()
    except Exception:
        pass
    for shape in slide.shapes:
        if shape.name == "PPT_SKILL_TITLE" and getattr(shape, "has_text_frame", False):
            return shape.text.strip()
    return ""


def command_inspect_deck(args: argparse.Namespace) -> int:
    pptx = require_pptx()
    source = Path(args.source_deck).resolve()
    prs = pptx.Presentation(str(source))
    layouts: list[dict[str, Any]] = []
    global_index = 0
    for master_index, master in enumerate(prs.slide_masters, start=1):
        for layout_index, layout in enumerate(master.slide_layouts, start=1):
            layouts.append({
                "global_index": global_index,
                "master_index": master_index,
                "layout_index_within_master": layout_index,
                "name": layout.name,
                "placeholders": [shape_record(shape) for shape in layout.placeholders],
            })
            global_index += 1
    slides: list[dict[str, Any]] = []
    fonts: set[str] = set()
    for index, slide in enumerate(prs.slides, start=1):
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                for paragraph in shape.text_frame.paragraphs:
                    for run in paragraph.runs:
                        if run.font.name:
                            fonts.add(run.font.name)
        notes = ""
        try:
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
                notes = slide.notes_slide.notes_text_frame.text
        except Exception:
            pass
        slides.append({
            "slide_index": index,
            "slide_id": slide.slide_id,
            "layout": slide.slide_layout.name,
            "title": deck_title(slide),
            "notes_characters": len(notes),
            "shapes": [shape_record(shape) for shape in slide.shapes],
        })
    theme_fonts: set[str] = set()
    with zipfile.ZipFile(source) as archive:
        for name in archive.namelist():
            if name.startswith("ppt/theme/") and name.endswith(".xml"):
                xml = archive.read(name).decode("utf-8", errors="replace")
                theme_fonts.update(match for match in re.findall(r"<a:latin[^>]*typeface=\"([^\"]+)\"", xml) if match)
    font_probes = {}
    fc_match = shutil.which("fc-match")
    if fc_match:
        for font in sorted(fonts | theme_fonts):
            probe = run_command([fc_match, "-f", "%{family}|%{file}", font], timeout=10)
            font_probes[font] = (probe.get("stdout") or probe.get("stderr") or "").strip()
    report = {
        "source_deck": str(source),
        "sha256": sha256(source),
        "inspected_at": utc_now(),
        "slide_width_in": inches(prs.slide_width),
        "slide_height_in": inches(prs.slide_height),
        "slide_count": len(prs.slides),
        "master_count": len(prs.slide_masters),
        "layouts": layouts,
        "slides": slides,
        "explicit_run_fonts": sorted(fonts),
        "theme_latin_typefaces": sorted(theme_fonts),
        "fontconfig_probes": font_probes,
        "note": "Layout indices are zero-based global indices; slide_index values are one-based.",
    }
    write_json(args.report, report)
    print(json.dumps({"status": "ok", "slides": len(prs.slides), "layouts": len(layouts), "report": str(args.report)}, ensure_ascii=False))
    return 0


def command_extract_pdf(args: argparse.Namespace) -> int:
    pdf = Path(args.pdf).resolve()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    pages_dir = out / "pages"
    pages_dir.mkdir(exist_ok=True)
    report: dict[str, Any] = {
        "pdf": str(pdf), "sha256": sha256(pdf), "started_at": utc_now(),
        "metadata": pdf_metadata(pdf), "status": "partial",
    }
    try:
        executable = require_tool("pdftotext")
        text_path = out / "full_text_layout.txt"
        result = run_command([executable, "-layout", str(pdf), str(text_path)], timeout=args.timeout)
        report["pdftotext"] = result
        if result.get("returncode") == 0 and text_path.exists():
            text = text_path.read_text(encoding="utf-8", errors="replace")
            pages = text.split("\f")
            if pages and not pages[-1].strip():
                pages.pop()
            page_files = []
            character_counts = []
            for index, content in enumerate(pages, start=1):
                page_path = pages_dir / f"page-{index:04d}.txt"
                page_path.write_text(content, encoding="utf-8")
                page_files.append(str(page_path))
                character_counts.append(len(re.sub(r"\s+", "", content)))
            report["page_text_files"] = page_files
            report["extracted_page_count"] = len(page_files)
            report["non_whitespace_characters_per_page"] = character_counts
            report["total_non_whitespace_characters"] = sum(character_counts)
            declared_pages = report["metadata"].get("Pages")
            if declared_pages and int(declared_pages) != len(page_files):
                report["page_count_warning"] = f"pdfinfo reports {declared_pages}; text split produced {len(page_files)}"
            empty_pages = [index for index, count in enumerate(character_counts, start=1) if count < 20]
            report["pages_with_fewer_than_20_non_whitespace_characters"] = empty_pages
            if not page_files or sum(character_counts) < 20 or (declared_pages and len(empty_pages) >= max(1, math.ceil(int(declared_pages) / 2))):
                report["status"] = "partial"
                report["failure_class"] = "text_layer_missing_or_low_coverage"
                report["uncertainty"] = "Text extraction returned little or no usable text. Render the actual pages and use permitted OCR; label OCR-derived evidence and uncertainties."
            else:
                report["status"] = "complete"
        else:
            report["failure_class"] = "encrypted_or_extraction_failed"
            report["uncertainty"] = "No reliable text layer was extracted; use permitted OCR/rendering and label OCR-derived text."
    except Exception as exc:
        report["status"] = "partial"
        report["failure_class"] = "tool_unavailable_or_execution_failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
    report["finished_at"] = utc_now()
    write_json(out / "extraction_report.json", report)
    print(json.dumps({"status": report["status"], "pages": report.get("extracted_page_count", 0), "failure_class": report.get("failure_class"), "report": str(out / "extraction_report.json")}, ensure_ascii=False))
    return 0 if report["status"] == "complete" else 1


def render_pdf_page(pdf: Path, page: int, dpi: int, out: Path, timeout: int = 90) -> dict[str, Any]:
    executable = require_tool("pdftoppm")
    out.parent.mkdir(parents=True, exist_ok=True)
    prefix = out.with_suffix("") if out.suffix.lower() == ".png" else out
    expected = prefix.with_suffix(".png")
    result = run_command([
        executable, "-f", str(page), "-l", str(page), "-singlefile", "-png", "-r", str(dpi), str(pdf), str(prefix)
    ], timeout=timeout)
    if result.get("returncode") != 0 or not expected.exists():
        raise RuntimeError(f"PDF rendering failed for page {page}: {result.get('stderr')}")
    return result


def command_render_page(args: argparse.Namespace) -> int:
    pdf = Path(args.pdf).resolve()
    out = Path(args.out).resolve()
    result = render_pdf_page(pdf, args.page, args.dpi, out, args.timeout)
    final_path = out if out.suffix.lower() == ".png" else out.with_suffix(".png")
    write_json(final_path.with_suffix(final_path.suffix + ".json"), {
        "source_pdf": str(pdf), "source_sha256": sha256(pdf), "pdf_page": args.page,
        "dpi": args.dpi, "rendered_png": str(final_path), "png_sha256": sha256(final_path),
        "command": result["command"], "created_at": utc_now(),
    })
    print(json.dumps({"status": "ok", "png": str(final_path), "sha256": sha256(final_path)}, ensure_ascii=False))
    return 0


def command_crop(args: argparse.Namespace) -> int:
    Image = require_pillow()
    pdf = Path(args.pdf).resolve()
    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    values = [float(value) for value in args.box.split(",")]
    if len(values) != 4:
        raise ValueError("--box must contain left,top,right,bottom")
    left, top, right, bottom = values
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        raise ValueError("Normalized crop coordinates must satisfy 0 <= left < right <= 1 and 0 <= top < bottom <= 1")
    with tempfile.TemporaryDirectory(prefix="pdf-page-", dir=str(out.parent)) as temporary:
        page_path = Path(temporary) / "source-page.png"
        render_pdf_page(pdf, args.page, args.dpi, page_path, args.timeout)
        with Image.open(page_path) as image:
            width, height = image.size
            pixel_box = (
                round(left * width), round(top * height),
                round(right * width), round(bottom * height),
            )
            cropped = image.crop(pixel_box)
            cropped.save(out)
    entry = {
        "timestamp": utc_now(), "source_pdf": str(pdf), "source_sha256": sha256(pdf),
        "pdf_page": args.page, "dpi": args.dpi, "normalized_box": values,
        "pixel_box": pixel_box, "asset": str(out), "asset_sha256": sha256(out),
        "source_id": args.source_id, "evidence_id": args.evidence_id, "locator": args.locator,
        "review_requirement": "Inspect the crop for complete axes, units, legend, caption context, and absence of distortion.",
    }
    append_jsonl(args.manifest, entry)
    print(json.dumps({"status": "ok", "asset": str(out), "pixel_box": pixel_box, "sha256": entry["asset_sha256"]}, ensure_ascii=False))
    return 0


def evidence_index(evidence: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    entries = evidence.get("entries", []) if isinstance(evidence, dict) else []
    sources = evidence.get("sources", []) if isinstance(evidence, dict) else []
    entry_map = {entry["evidence_id"]: entry for entry in entries if isinstance(entry, dict) and entry.get("evidence_id")}
    source_map = {source["source_id"]: source for source in sources if isinstance(source, dict) and source.get("source_id")}
    return entry_map, source_map


def short_evidence_source(entry: dict[str, Any]) -> str:
    if entry.get("short_citation"):
        return str(entry["short_citation"])
    source = entry.get("source_id", "unknown_source")
    locator = entry.get("locator") or entry.get("section") or entry.get("locator_value") or "located evidence"
    page = entry.get("pdf_page")
    page_text = f", PDF p. {page}" if page else ""
    return f"{source}, {locator}{page_text}"


def collect_slide_evidence(slide: dict[str, Any]) -> list[str]:
    identifiers: list[str] = []

    def add(value: Any) -> None:
        if isinstance(value, str) and value and value not in identifiers:
            identifiers.append(value)
        elif isinstance(value, list):
            for item in value:
                add(item)

    add(slide.get("evidence_ids"))
    for bullet in slide.get("bullets", []) or []:
        if isinstance(bullet, dict):
            add(bullet.get("evidence_ids"))
    for visual in slide.get("visuals", []) or []:
        add(visual.get("evidence_id"))
    notes = slide.get("notes")
    if isinstance(notes, dict):
        add(notes.get("evidence_ids"))
    return identifiers


def validate_plan_links(plan: dict[str, Any], evidence: dict[str, Any]) -> None:
    entry_map, source_map = evidence_index(evidence)
    errors: list[str] = []
    if plan.get("case_id") != evidence.get("case_id"):
        errors.append("slide_plan.case_id and evidence.case_id differ")
    entries = evidence.get("entries", [])
    sources = evidence.get("sources", [])
    if len(entry_map) != len(entries):
        errors.append("Duplicate or missing evidence_id values")
    if len(source_map) != len(sources):
        errors.append("Duplicate or missing source_id values")
    for source_id, source in source_map.items():
        if not source.get("path") and not source.get("citation"):
            errors.append(f"Source {source_id} lacks path/citation")
    for evidence_id, entry in entry_map.items():
        if entry.get("source_id") not in source_map:
            errors.append(f"Evidence {evidence_id} has unknown source_id {entry.get('source_id')}")
        if not entry.get("support_relation"):
            errors.append(f"Evidence {evidence_id} lacks support_relation")
    targeted_indices: set[int] = set()
    insert_positions: set[int] = set()
    removed_indices = {int(index) for index in plan.get("remove_slide_indices", [])}
    for slide_number, slide in enumerate(plan.get("slides", []), start=1):
        slide_id = slide.get("id", f"plan item {slide_number}")
        has_index = slide.get("slide_index") is not None
        action = slide.get("action", "edit" if has_index else "new")
        if action == "new" and has_index:
            errors.append(f"Slide {slide_id}: action new forbids slide_index")
        if action in {"edit", "keep"} and not has_index:
            errors.append(f"Slide {slide_id}: action {action} requires slide_index")
        if plan.get("existing_slides") == "remove" and action in {"edit", "keep"}:
            errors.append(f"Slide {slide_id}: {action} is incompatible with existing_slides=remove")
        insert_at = slide.get("insert_at")
        if insert_at is not None:
            if action != "new":
                errors.append(f"Slide {slide_id}: insert_at is only valid for action=new")
            position = int(insert_at)
            if plan.get("expected_slide_count") and position > int(plan["expected_slide_count"]):
                errors.append(f"Slide {slide_id}: insert_at exceeds expected final slide count")
            if position in insert_positions:
                errors.append(f"Slide {slide_id}: duplicate requested final insert_at {position}")
            insert_positions.add(position)
        if has_index:
            index = int(slide["slide_index"])
            if index in targeted_indices:
                errors.append(f"Slide {slide_id}: duplicate target slide_index {index}")
            if index in removed_indices:
                errors.append(f"Slide {slide_id}: targets removed slide_index {index}")
            targeted_indices.add(index)
        identifiers = collect_slide_evidence(slide)
        if not identifiers:
            errors.append(f"Slide {slide_id} has no evidence_ids")
        for evidence_id in identifiers:
            if evidence_id not in entry_map:
                errors.append(f"Slide {slide_id} references unknown evidence {evidence_id}")
        for bullet_index, bullet in enumerate(slide.get("bullets", []) or [], start=1):
            if not isinstance(bullet, dict) or not bullet.get("text", "").strip():
                errors.append(f"Slide {slide_id} bullet {bullet_index} must be an object with nonempty text")
                continue
            bullet_ids = bullet.get("evidence_ids")
            if not bullet_ids:
                errors.append(f"Slide {slide_id} bullet {bullet_index} lacks its own evidence_ids")
        notes = slide.get("notes")
        if action != "keep":
            if not isinstance(notes, dict):
                errors.append(f"Slide {slide_id}: notes must be an object with substantive talk_track and evidence_ids")
            else:
                if not notes.get("talk_track", "").strip():
                    errors.append(f"Slide {slide_id}: notes.talk_track is empty")
                if not notes.get("purpose", "").strip() or not notes.get("transition", "").strip():
                    errors.append(f"Slide {slide_id}: notes require purpose and transition")
                if not notes.get("evidence_ids"):
                    errors.append(f"Slide {slide_id}: notes lack evidence_ids")
        for visual in slide.get("visuals", []) or []:
            evidence_id = visual.get("evidence_id")
            entry = entry_map.get(evidence_id, {})
            expected_hash = entry.get("asset_sha256")
            if expected_hash and Path(visual.get("path", "")).is_file():
                actual_hash = sha256(visual["path"])
                if actual_hash != expected_hash:
                    errors.append(f"Slide {slide_id}: visual hash does not match {evidence_id}.asset_sha256")
    if errors:
        raise ValueError("Evidence/action validation failed:\n" + "\n".join(errors))


def flatten_layouts(prs: Any) -> list[Any]:
    return [layout for master in prs.slide_masters for layout in master.slide_layouts]


def select_layout(prs: Any, slide_spec: dict[str, Any]) -> Any:
    layouts = flatten_layouts(prs)
    if not layouts:
        raise ValueError("Source deck contains no slide layouts")
    if slide_spec.get("layout_index") is not None:
        index = int(slide_spec["layout_index"])
        if index < 0 or index >= len(layouts):
            raise ValueError(f"layout_index {index} outside 0..{len(layouts)-1}")
        return layouts[index]
    name = slide_spec.get("layout")
    if name is not None:
        for layout in layouts:
            if layout.name == str(name):
                return layout
        for layout in layouts:
            if layout.name.casefold() == str(name).casefold():
                return layout
        raise ValueError(f"Layout not found: {name}. Run inspect-deck and use an actual layout name/index.")
    for preferred in ("Title and Content", "Content", "Blank"):
        for layout in layouts:
            if layout.name.casefold() == preferred.casefold():
                return layout
    return layouts[0]


def remove_all_slides(prs: Any) -> None:
    slide_id_list = prs.slides._sldIdLst
    for slide_id in list(slide_id_list):
        relationship_id = slide_id.rId
        prs.part.drop_rel(relationship_id)
        slide_id_list.remove(slide_id)


def emu_inches(value: float) -> int:
    return int(round(value * 914400))


def set_shape_box(shape: Any, box: list[float]) -> None:
    shape.left = emu_inches(box[0])
    shape.top = emu_inches(box[1])
    shape.width = emu_inches(box[2])
    shape.height = emu_inches(box[3])


def normalized_to_inches(box: list[float], prs: Any) -> list[float]:
    if len(box) != 4:
        raise ValueError("normalized boxes require left,top,width,height")
    width = float(prs.slide_width) / 914400
    height = float(prs.slide_height) / 914400
    return [box[0] * width, box[1] * height, box[2] * width, box[3] * height]


def find_body_placeholder(slide: Any, requested_idx: int | None = None) -> Any:
    if requested_idx is not None:
        try:
            return slide.placeholders[requested_idx]
        except KeyError as exc:
            raise ValueError(f"Requested body placeholder idx {requested_idx} not found") from exc
    excluded = {"TITLE", "CENTER_TITLE", "SUBTITLE", "DATE", "FOOTER", "SLIDE_NUMBER"}
    for placeholder in slide.placeholders:
        kind = str(placeholder.placeholder_format.type)
        if getattr(placeholder, "has_text_frame", False) and not any(token in kind for token in excluded):
            return placeholder
    return None


def bullet_text(bullet: Any) -> str:
    return str(bullet.get("text", "")) if isinstance(bullet, dict) else str(bullet)


def apply_run_style(text_frame: Any, specification: dict[str, Any], prefix: str) -> None:
    size = specification.get(f"{prefix}_font_size_pt")
    family = specification.get(f"{prefix}_font_family")
    color = specification.get(f"{prefix}_color")
    for paragraph in text_frame.paragraphs:
        for run in paragraph.runs:
            if size is not None:
                from pptx.util import Pt  # type: ignore
                run.font.size = Pt(float(size))
            if family:
                run.font.name = str(family)
            if color:
                from pptx.dml.color import RGBColor  # type: ignore
                run.font.color.rgb = RGBColor.from_string(str(color).lstrip("#"))


def fill_bullets(shape: Any, bullets: list[Any], slide_spec: dict[str, Any]) -> None:
    text_frame = shape.text_frame
    text_frame.clear()
    text_frame.word_wrap = True
    for index, bullet in enumerate(bullets):
        paragraph = text_frame.paragraphs[0] if index == 0 else text_frame.add_paragraph()
        paragraph.text = bullet_text(bullet)
        if isinstance(bullet, dict):
            paragraph.level = int(bullet.get("level", 0))
            if bullet.get("bold") is not None:
                for run in paragraph.runs:
                    run.font.bold = bool(bullet["bold"])
    apply_run_style(text_frame, slide_spec, "body")


def add_textbox(slide: Any, box: list[float], text: str, font_size: float | None = None,
                color: str | None = None, font_family: str | None = None) -> Any:
    from pptx.util import Pt  # type: ignore
    from pptx.dml.color import RGBColor  # type: ignore
    shape = slide.shapes.add_textbox(*(emu_inches(value) for value in box))
    shape.text_frame.word_wrap = True
    shape.text_frame.text = text
    for paragraph in shape.text_frame.paragraphs:
        for run in paragraph.runs:
            if font_size is not None:
                run.font.size = Pt(font_size)
            if color:
                run.font.color.rgb = RGBColor.from_string(color.lstrip("#"))
            if font_family:
                run.font.name = font_family
    return shape


def add_picture_contain(slide: Any, image_path: Path, box: list[float]) -> Any:
    Image = require_pillow()
    with Image.open(image_path) as image:
        pixel_width, pixel_height = image.size
    if pixel_width <= 0 or pixel_height <= 0:
        raise ValueError(f"Invalid image dimensions: {image_path}")
    box_ratio = box[2] / box[3]
    image_ratio = pixel_width / pixel_height
    if image_ratio >= box_ratio:
        width = box[2]
        height = width / image_ratio
    else:
        height = box[3]
        width = height * image_ratio
    left = box[0] + (box[2] - width) / 2
    top = box[1] + (box[3] - height) / 2
    return slide.shapes.add_picture(str(image_path), emu_inches(left), emu_inches(top), emu_inches(width), emu_inches(height))


def format_notes(notes: Any, identifiers: list[str], entry_map: dict[str, Any]) -> str:
    if isinstance(notes, str):
        body = notes
    elif isinstance(notes, dict):
        labels = (("purpose", "Purpose"), ("talk_track", "Talk track"), ("transition", "Transition"), ("qa", "Q&A"))
        body = "\n".join(f"{label}: {notes[key]}" for key, label in labels if notes.get(key))
    else:
        body = ""
    references = []
    for identifier in identifiers:
        if identifier in entry_map:
            references.append(f"{identifier}: {short_evidence_source(entry_map[identifier])}")
    if references:
        body += ("\n" if body else "") + "Evidence: " + " | ".join(references)
    return body.strip()


def command_build(args: argparse.Namespace) -> int:
    pptx = require_pptx()
    plan = read_json(args.plan)
    evidence = read_json(args.evidence)
    schema_dir = Path(args.schema_dir).resolve()
    schema_errors = []
    schema_errors.extend(validate_with_jsonschema(plan, read_json(schema_dir / "slide_plan.schema.json"), "slide_plan"))
    schema_errors.extend(validate_with_jsonschema(evidence, read_json(schema_dir / "evidence_map.schema.json"), "evidence"))
    if schema_errors:
        raise ValueError("Resource Schema validation failed:\n" + "\n".join(schema_errors))
    validate_plan_links(plan, evidence)
    policy = plan.get("existing_slides")
    if policy not in {"keep", "remove"}:
        raise ValueError("slide_plan.existing_slides must explicitly be 'keep' or 'remove'")
    source = Path(args.source_deck).resolve()
    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    prs = pptx.Presentation(str(source))
    original_slide_count = len(prs.slides)
    original_slides = {index: prs.slides[index - 1] for index in range(1, original_slide_count + 1)}
    original_xml_hashes = {index: hashlib.sha256(slide.part.blob).hexdigest() for index, slide in original_slides.items()}
    if policy == "remove":
        remove_all_slides(prs)
    else:
        for index in sorted(plan.get("remove_slide_indices", []), reverse=True):
            if index < 1 or index > original_slide_count:
                raise ValueError(f"remove_slide_indices contains invalid original slide {index}")
            slide_id_list = prs.slides._sldIdLst
            slide_id = slide_id_list[index - 1]
            prs.part.drop_rel(slide_id.rId)
            slide_id_list.remove(slide_id)
    if policy == "keep":
        removed = set(plan.get("remove_slide_indices", []))
        targeted = {int(slide["slide_index"]) for slide in plan.get("slides", []) if slide.get("slide_index") is not None}
        unplanned = sorted(set(original_slides) - removed - targeted)
        if unplanned:
            raise ValueError(f"Every retained original slide must be explicitly planned as edit/keep or authorized in remove_slide_indices: {unplanned}")
    entry_map, _ = evidence_index(evidence)
    build_slides: list[dict[str, Any]] = []
    built_slide_objects: list[Any] = []
    insert_requests: list[tuple[dict[str, Any], Any]] = []
    slide_width = float(prs.slide_width) / 914400
    slide_height = float(prs.slide_height) / 914400

    for plan_index, slide_spec in enumerate(plan.get("slides", []), start=1):
        slide_id = slide_spec.get("id", f"S{plan_index:02d}")
        action = slide_spec.get("action", "edit" if slide_spec.get("slide_index") is not None else "new")
        original_index = None
        if action in {"edit", "keep"}:
            original_index = int(slide_spec["slide_index"])
            if original_index < 1 or original_index > original_slide_count:
                raise ValueError(f"Slide {slide_id}: original slide_index {original_index} outside source deck")
            slide = original_slides[original_index]
        else:
            layout = select_layout(prs, slide_spec)
            slide = prs.slides.add_slide(layout)
            if slide_spec.get("insert_at") is not None:
                insert_requests.append((slide_spec, slide))
        if action == "keep":
            unchanged = hashlib.sha256(slide.part.blob).hexdigest() == original_xml_hashes[original_index]
            if not unchanged:
                raise RuntimeError(f"Slide {slide_id}: action keep changed original slide XML")
            build_slides.append({"id": slide_id, "original_slide_index": original_index, "action": "keep", "title": deck_title(slide), "source_xml_unchanged": unchanged})
            built_slide_objects.append(slide)
            continue

        clear_names = set(slide_spec.get("clear_shape_names", []))
        if clear_names:
            existing_names = {shape.name for shape in slide.shapes}
            missing_names = sorted(clear_names - existing_names)
            if missing_names:
                raise ValueError(f"Slide {slide_id}: clear_shape_names not found: {missing_names}")
            for shape in list(slide.shapes):
                if shape.name in clear_names:
                    element = shape._element
                    element.getparent().remove(element)

        title = str(slide_spec.get("title", slide_spec.get("claim", ""))).strip()
        title_shape = slide.shapes.title
        if title_shape is not None:
            title_shape.text_frame.text = title
            apply_run_style(title_shape.text_frame, slide_spec, "title")
        elif title:
            title_box = slide_spec.get("title_box") or [0.55, 0.28, slide_width - 1.1, 0.85]
            if slide_spec.get("title_box_normalized"):
                title_box = normalized_to_inches(slide_spec["title_box_normalized"], prs)
            created_title = add_textbox(slide, title_box, title, slide_spec.get("title_font_size_pt", 28),
                                        slide_spec.get("title_color"), slide_spec.get("title_font_family"))
            created_title.name = "PPT_SKILL_TITLE"

        bullets = slide_spec.get("bullets", []) or []
        body_shape = find_body_placeholder(slide, slide_spec.get("body_placeholder_idx"))
        if body_shape is not None and not getattr(body_shape, "has_text_frame", False):
            body_shape = None
        fallback_body_box = slide_spec.get("body_box") or [0.6, 1.4, slide_width - 1.2, slide_height - 2.15]
        if slide_spec.get("body_box_normalized"):
            fallback_body_box = normalized_to_inches(slide_spec["body_box_normalized"], prs)
        if body_shape is not None and slide_spec.get("body_box"):
            set_shape_box(body_shape, fallback_body_box)
        if body_shape is not None:
            content_box = [inches(body_shape.left), inches(body_shape.top), inches(body_shape.width), inches(body_shape.height)]
        else:
            content_box = list(fallback_body_box)
        if bullets:
            if body_shape is None:
                body_shape = add_textbox(slide, content_box, "")
            fill_bullets(body_shape, bullets, slide_spec)
        elif body_shape is not None and slide_spec.get("clear_body", True):
            body_shape.text_frame.clear()

        visuals = slide_spec.get("visuals", []) or []
        automatic_visuals = [visual for visual in visuals if not visual.get("box") and not visual.get("box_normalized") and visual.get("placeholder_idx") is None]
        visual_region = None
        if automatic_visuals:
            if bullets and body_shape is not None:
                body_width = content_box[2] * float(slide_spec.get("text_column_fraction", 0.46))
                body_shape.width = emu_inches(body_width)
                gap = 0.18
                visual_region = [content_box[0] + body_width + gap, content_box[1], content_box[2] - body_width - gap, content_box[3]]
            else:
                visual_region = list(content_box)
        auto_index = 0
        for visual_index, visual in enumerate(visuals, start=1):
            image_path = Path(visual["path"]).resolve()
            if not image_path.exists():
                raise FileNotFoundError(f"Slide {slide_id}: visual asset missing: {image_path}")
            evidence_id = visual.get("evidence_id")
            if evidence_id not in entry_map:
                raise ValueError(f"Slide {slide_id}: visual has unknown evidence_id {evidence_id}")
            caption = visual.get("caption") or "Source: " + short_evidence_source(entry_map[evidence_id])
            placeholder_idx = visual.get("placeholder_idx")
            if placeholder_idx is not None:
                try:
                    placeholder = slide.placeholders[int(placeholder_idx)]
                    picture_box = [inches(placeholder.left), inches(placeholder.top), inches(placeholder.width), inches(placeholder.height)]
                    # insert_picture uses crop-to-fill and can remove axes/units. Use the
                    # placeholder only as geometry, then insert an uncropped contain image.
                    placeholder_element = placeholder._element
                    placeholder_element.getparent().remove(placeholder_element)
                    add_picture_contain(slide, image_path, picture_box)
                except Exception as exc:
                    raise ValueError(f"Slide {slide_id}: cannot fit picture into placeholder {placeholder_idx}: {exc}") from exc
            else:
                if visual.get("box_normalized"):
                    picture_box = normalized_to_inches(visual["box_normalized"], prs)
                elif visual.get("box"):
                    picture_box = [float(x) for x in visual["box"]]
                else:
                    count = len(automatic_visuals)
                    caption_height = float(visual.get("caption_height_in", 0.38))
                    slot_height = visual_region[3] / count
                    picture_box = [
                        visual_region[0], visual_region[1] + auto_index * slot_height,
                        visual_region[2], max(0.2, slot_height - caption_height - 0.08),
                    ]
                    auto_index += 1
                if len(picture_box) != 4 or picture_box[2] <= 0 or picture_box[3] <= 0:
                    raise ValueError(f"Slide {slide_id}: invalid visual box")
                add_picture_contain(slide, image_path, picture_box)
            if visual.get("show_caption", True):
                caption_box = visual.get("caption_box") or [picture_box[0], picture_box[1] + picture_box[3] + 0.03, picture_box[2], float(visual.get("caption_height_in", 0.32))]
                add_textbox(slide, caption_box, str(caption), float(visual.get("caption_font_size_pt", 11)),
                            visual.get("caption_color") or slide_spec.get("caption_color"),
                            visual.get("caption_font_family") or slide_spec.get("caption_font_family"))

        identifiers = collect_slide_evidence(slide_spec)
        source_line = slide_spec.get("source_line")
        if source_line is None and identifiers:
            citations = list(dict.fromkeys(short_evidence_source(entry_map[item]) for item in identifiers if item in entry_map))
            if len(citations) > 3:
                citations = citations[:3] + [f"+{len(citations)-3} more in evidence_map.json"]
            source_line = "Sources: " + "; ".join(citations)
        if source_line and slide_spec.get("show_source_line", True):
            source_idx = slide_spec.get("source_placeholder_idx")
            source_shape = find_body_placeholder(slide, source_idx) if source_idx is not None else None
            if source_shape is not None:
                source_shape.text_frame.text = str(source_line)
                apply_run_style(source_shape.text_frame, slide_spec, "source")
            else:
                source_box = slide_spec.get("source_box") or [0.55, slide_height - 0.48, slide_width - 1.1, 0.28]
                if slide_spec.get("source_box_normalized"):
                    source_box = normalized_to_inches(slide_spec["source_box_normalized"], prs)
                add_textbox(slide, source_box, str(source_line), float(slide_spec.get("source_font_size_pt", 10)),
                            slide_spec.get("source_color"), slide_spec.get("source_font_family"))

        notes_text = format_notes(slide_spec.get("notes"), identifiers, entry_map)
        if notes_text:
            notes_frame = slide.notes_slide.notes_text_frame
            if notes_frame is None:
                raise RuntimeError(f"Slide {slide_id}: notes placeholder unavailable in source deck")
            notes_frame.text = notes_text
        build_slides.append({
            "id": slide_id, "original_slide_index": original_index, "action": action,
            "title": title, "layout": slide.slide_layout.name, "evidence_ids": identifiers,
            "notes_characters": len(notes_text), "shape_count": len(slide.shapes),
        })
        built_slide_objects.append(slide)

    # Apply requested final positions in ascending order, independent of plan order.
    # This avoids an earlier insert shifting a later request away from its target.
    for slide_spec, slide_object in sorted(insert_requests, key=lambda item: int(item[0]["insert_at"])):
        insert_at = int(slide_spec["insert_at"])
        if insert_at < 1 or insert_at > len(prs.slides):
            raise ValueError(f"Slide {slide_spec.get('id')}: final insert_at {insert_at} outside 1..{len(prs.slides)}")
        slide_id_list = prs.slides._sldIdLst
        slide_id_element = next(item for item in slide_id_list if int(item.id) == slide_object.slide_id)
        slide_id_list.remove(slide_id_element)
        slide_id_list.insert(insert_at - 1, slide_id_element)

    # Materialize final positions only after all authorized insertions/reordering.
    final_positions = {slide.slide_id: index for index, slide in enumerate(prs.slides, start=1)}
    for slide_spec, build_record, slide_object in zip(plan.get("slides", []), build_slides, built_slide_objects):
        final_index = final_positions[slide_object.slide_id]
        slide_spec["deck_slide_index"] = final_index
        build_record["deck_slide_index"] = final_index

    prs.save(str(output))
    with zipfile.ZipFile(output) as archive:
        corrupt = archive.testzip()
        if corrupt:
            raise RuntimeError(f"PPTX ZIP integrity failure at {corrupt}")
    protected_prefixes = ("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")
    source_protected_parts = zip_part_hashes(source, protected_prefixes)
    output_protected_parts = zip_part_hashes(output, protected_prefixes)
    changed_protected_parts = [
        name for name in sorted(set(source_protected_parts) | set(output_protected_parts))
        if source_protected_parts.get(name) != output_protected_parts.get(name)
    ]
    if not plan.get("title") and plan.get("presentation_title"):
        plan["title"] = plan["presentation_title"]
    write_json(output.parent / "slide_plan.json", plan)
    write_json(output.parent / "evidence_map.json", evidence)
    report = {
        "status": "built", "built_at": utc_now(), "source_deck": str(source),
        "source_deck_sha256": sha256(source), "output": str(output), "output_sha256": sha256(output),
        "existing_slides_policy": policy, "authorized_remove_slide_indices": plan.get("remove_slide_indices", []),
        "slide_count": len(prs.slides), "slides": build_slides,
        "protected_master_layout_theme_parts_changed": changed_protected_parts,
        "scientific_validation_boundary": "This build validates identifiers and file integrity, not whether source interpretations are scientifically correct.",
    }
    write_json(args.report, report)
    if Path(args.report).resolve() != output.parent / "build_report.json":
        write_json(output.parent / "build_report.json", report)
    append_jsonl(output.parent / "change_log.jsonl", {
        "timestamp": utc_now(), "object": "presentation.pptx", "action": "build",
        "reason": "Apply the evidence-linked slide plan to the actual source deck",
        "result": f"{len(prs.slides)} slides; source deck {source}; SHA-256 {report['output_sha256']}",
    })
    print(json.dumps({"status": "built", "slides": len(prs.slides), "output": str(output), "sha256": report["output_sha256"]}, ensure_ascii=False))
    return 0


def make_contact_sheet(preview_paths: list[Path], target: Path) -> None:
    Image = require_pillow()
    from PIL import ImageDraw  # type: ignore
    if not preview_paths:
        return
    columns = 3
    thumb_width = 420
    thumb_height = 260
    label_height = 28
    margin = 16
    rows = math.ceil(len(preview_paths) / columns)
    sheet = Image.new("RGB", (margin + columns * (thumb_width + margin), margin + rows * (thumb_height + label_height + margin)), "white")
    draw = ImageDraw.Draw(sheet)
    for index, path in enumerate(preview_paths):
        with Image.open(path) as image:
            image = image.convert("RGB")
            image.thumbnail((thumb_width, thumb_height))
            x = margin + (index % columns) * (thumb_width + margin)
            y = margin + (index // columns) * (thumb_height + label_height + margin)
            sheet.paste(image, (x + (thumb_width - image.width) // 2, y + (thumb_height - image.height) // 2))
            draw.text((x, y + thumb_height + 5), f"Slide {index + 1}", fill="black")
    sheet.save(target)


def command_render(args: argparse.Namespace) -> int:
    deck = Path(args.deck).resolve()
    output_dir = Path(args.output_dir).resolve()
    preview_dir = Path(args.preview_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    preview_dir.mkdir(parents=True, exist_ok=True)
    office = shutil.which("libreoffice") or shutil.which("soffice")
    if not office:
        raise RuntimeError("LibreOffice/soffice is unavailable; cannot perform required real rendering")
    pdf = output_dir / (deck.stem + ".pdf")
    if pdf.exists():
        pdf.unlink()
    effective_timeout = args.timeout
    budget_path = Path("/app/work/budget.json")
    if budget_path.exists():
        budget = read_json(budget_path)
        remaining = float(budget.get("suggested_internal_deadline_epoch", time.time())) - time.time()
        if remaining < 60:
            raise RuntimeError("Insufficient budget for a new render cycle; finalize honest partial outputs instead")
        effective_timeout = max(5, min(args.timeout, int(remaining - 30)))
    work_parent = Path("/app/work") if Path("/app/work").is_dir() else output_dir.parent
    with tempfile.TemporaryDirectory(prefix="lo-profile-", dir=str(work_parent)) as profile:
        result = run_command([
            office, f"-env:UserInstallation={Path(profile).as_uri()}", "--headless",
            "--convert-to", "pdf", "--outdir", str(output_dir), str(deck),
        ], timeout=effective_timeout)
    if result.get("returncode") != 0 or not pdf.exists():
        report = {"status": "failed", "deck": str(deck), "libreoffice": result, "created_at": utc_now()}
        write_json(output_dir / "render_report.json", report)
        raise RuntimeError(f"LibreOffice export failed: {result.get('stderr') or result.get('stdout')}")
    for old in preview_dir.glob("slide-*.png"):
        if re.fullmatch(r"slide-\d+\.png", old.name):
            old.unlink()
    for old in preview_dir.glob("raw-slide-*.png"):
        if re.fullmatch(r"raw-slide-\d+\.png", old.name):
            old.unlink()
    executable = require_tool("pdftoppm")
    prefix = preview_dir / "raw-slide"
    raster = run_command([executable, "-png", "-r", str(args.dpi), str(pdf), str(prefix)], timeout=effective_timeout)
    if raster.get("returncode") != 0:
        raise RuntimeError(f"PDF preview rendering failed: {raster.get('stderr')}")
    raw_paths = sorted(preview_dir.glob("raw-slide-*.png"), key=lambda path: int(re.search(r"(\d+)$", path.stem).group(1)))
    previews: list[Path] = []
    for index, raw in enumerate(raw_paths, start=1):
        target = preview_dir / f"slide-{index:03d}.png"
        raw.replace(target)
        previews.append(target)
    make_contact_sheet(previews, preview_dir / "contact_sheet.png")
    metadata = pdf_metadata(pdf)
    report = {
        "status": "rendered", "created_at": utc_now(), "deck": str(deck), "deck_sha256": sha256(deck),
        "pdf": str(pdf), "pdf_sha256": sha256(pdf), "pdf_metadata": metadata,
        "preview_dir": str(preview_dir), "preview_count": len(previews),
        "previews": [str(path) for path in previews],
        "preview_sha256": {path.name: sha256(path) for path in previews},
        "contact_sheet": str(preview_dir / "contact_sheet.png"),
        "libreoffice": result, "pdftoppm": raster,
        "boundary": "Successful export is not a substitute for actual visual inspection.",
    }
    write_json(output_dir / "render_report.json", report)
    append_jsonl(output_dir / "change_log.jsonl", {
        "timestamp": utc_now(), "object": "presentation.pdf", "action": "render",
        "reason": "Create real PDF and PNG artifacts for layout inspection",
        "result": f"PDF and {len(previews)} previews generated from deck SHA-256 {report['deck_sha256']}",
    })
    print(json.dumps({"status": "rendered", "pdf": str(pdf), "previews": len(previews), "contact_sheet": str(preview_dir / "contact_sheet.png")}, ensure_ascii=False))
    return 0


def check_record(checks: list[dict[str, Any]], check_id: str, status: str, detail: Any) -> None:
    checks.append({"id": check_id, "status": status, "detail": detail})


def normalized_text(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text.casefold())).strip()


def verify_notes_similarity(visible: str, notes: str) -> float:
    left = normalized_text(visible)
    right = normalized_text(notes)
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, left, right).ratio()


def command_verify(args: argparse.Namespace) -> int:
    pptx = require_pptx()
    case = read_json(args.case)
    plan = read_json(args.plan)
    evidence = read_json(args.evidence)
    output_dir = Path(args.output_dir).resolve()
    deck = Path(args.deck).resolve()
    current_deck_hash = sha256(deck)
    checks: list[dict[str, Any]] = []

    schema_dir = Path(args.schema_dir).resolve()
    resource_schema_errors = []
    resource_schema_errors.extend(validate_with_jsonschema(plan, read_json(schema_dir / "slide_plan.schema.json"), "slide_plan"))
    resource_schema_errors.extend(validate_with_jsonschema(evidence, read_json(schema_dir / "evidence_map.schema.json"), "evidence"))
    check_record(checks, "resource_json_schemas", "fail" if resource_schema_errors else "pass", resource_schema_errors)
    try:
        validate_plan_links(plan, evidence)
        check_record(checks, "action_and_bullet_evidence_rules", "pass", "Action/index matrix, notes substance, unique IDs, and per-bullet links validated")
    except ValueError as exc:
        check_record(checks, "action_and_bullet_evidence_rules", "fail", str(exc))

    required_files = ["presentation.pptx", "slide_plan.json", "evidence_map.json", "build_report.json", "render_report.json", "sources.json", "run_record.json", "change_log.jsonl", "result.json"]
    missing = [name for name in required_files if not (output_dir / name).is_file()]
    check_record(checks, "required_text_and_deck_files", "fail" if missing else "pass", {"missing": missing})
    try:
        with zipfile.ZipFile(deck) as archive:
            corrupt = archive.testzip()
        check_record(checks, "pptx_zip_integrity", "fail" if corrupt else "pass", {"corrupt_member": corrupt})
    except Exception as exc:
        check_record(checks, "pptx_zip_integrity", "fail", str(exc))
        prs = None
    if 'prs' not in locals() or prs is None:
        try:
            prs = pptx.Presentation(str(deck))
        except Exception as exc:
            report = {"status": "fail", "automated_checks": checks, "fatal": str(exc)}
            write_json(args.report, report)
            return 1
    else:
        prs = pptx.Presentation(str(deck))
    check_record(checks, "pptx_open", "pass", {"slides": len(prs.slides), "masters": len(prs.slide_masters)})

    constraints_path = Path(args.constraints).resolve() if args.constraints else Path(args.plan).resolve().parent / "constraints.json"
    constraints = read_json(constraints_path) if constraints_path.exists() else {}
    expected = constraints.get("slide_count_exact") or plan.get("expected_slide_count") or plan.get("slide_count_exact")
    if expected is not None:
        check_record(checks, "exact_slide_count", "pass" if len(prs.slides) == int(expected) else "fail", {"expected": expected, "actual": len(prs.slides), "constraints_path": str(constraints_path) if constraints else None})
    maximum = constraints.get("slide_count_max") or plan.get("slide_count_max")
    if maximum is not None:
        check_record(checks, "maximum_slide_count", "pass" if len(prs.slides) <= int(maximum) else "fail", {"maximum": maximum, "actual": len(prs.slides)})
    mapping_errors = []
    mapped_indices = []
    for slide_spec in plan.get("slides", []):
        final_index = slide_spec.get("deck_slide_index")
        if final_index is None:
            mapping_errors.append(f"{slide_spec.get('id')}: missing deck_slide_index; verify against the final output slide_plan.json")
            continue
        mapped_indices.append(int(final_index))
        if int(final_index) < 1 or int(final_index) > len(prs.slides):
            mapping_errors.append(f"{slide_spec.get('id')}: deck_slide_index outside final deck")
            continue
        actual_title = deck_title(prs.slides[int(final_index) - 1])
        if slide_spec.get("title") != actual_title:
            mapping_errors.append(f"{slide_spec.get('id')}: title differs from final deck at slide {final_index}")
        if slide_spec.get("insert_at") is not None and int(final_index) != int(slide_spec["insert_at"]):
            mapping_errors.append(f"{slide_spec.get('id')}: requested final insert_at {slide_spec['insert_at']} but actual position is {final_index}")
    if sorted(mapped_indices) != list(range(1, len(prs.slides) + 1)):
        mapping_errors.append("Plan deck_slide_index values do not cover every final slide exactly once")
    check_record(checks, "final_slide_order_and_titles", "fail" if mapping_errors else "pass", mapping_errors)
    build_report_path = output_dir / "build_report.json"
    build_report = read_json(build_report_path) if build_report_path.exists() else {}
    changed_protected = build_report.get("protected_master_layout_theme_parts_changed", [])
    keep_failures = [slide for slide in build_report.get("slides", []) if slide.get("action") == "keep" and not slide.get("source_xml_unchanged")]
    build_report_current = build_report.get("output_sha256") == current_deck_hash
    preservation_failures = list(keep_failures)
    if not build_report_current:
        preservation_failures.append("build_report.output_sha256 does not match the current PPTX; rebuild after any external edit")
    check_record(checks, "template_and_keep_page_preservation", "fail" if preservation_failures else ("warn" if changed_protected else "pass"), {"build_report_current": build_report_current, "changed_master_layout_theme_parts": changed_protected, "changed_keep_pages": keep_failures})

    entries = evidence.get("entries", [])
    sources = evidence.get("sources", [])
    entry_map, source_map = evidence_index(evidence)
    check_record(checks, "unique_evidence_ids", "pass" if len(entry_map) == len(entries) else "fail", {"entries": len(entries), "unique": len(entry_map)})
    bad_entries = []
    for entry in entries:
        if not isinstance(entry, dict):
            bad_entries.append("non-object entry")
            continue
        identifier = entry.get("evidence_id", "UNKNOWN")
        if entry.get("source_id") not in source_map:
            bad_entries.append(f"{identifier}: unknown source")
        if not (entry.get("locator") or entry.get("section") or entry.get("locator_value")):
            bad_entries.append(f"{identifier}: no locator")
        if entry.get("source_id") != "task" and entry.get("evidence_type") != "task_metadata":
            if not entry.get("pdf_page") and not entry.get("external_url") and not entry.get("source_location"):
                bad_entries.append(f"{identifier}: no page/source location")
            if not entry.get("quote") and not entry.get("caption") and not entry.get("text_unavailable_reason"):
                bad_entries.append(f"{identifier}: no quote/caption or explicit text-unavailable reason")
    check_record(checks, "evidence_entry_completeness", "fail" if bad_entries else "pass", bad_entries)

    link_errors: list[str] = []
    for slide in plan.get("slides", []):
        for identifier in collect_slide_evidence(slide):
            if identifier not in entry_map:
                link_errors.append(f"{slide.get('id')}: unknown {identifier}")
        if not collect_slide_evidence(slide) and slide.get("action") != "keep":
            link_errors.append(f"{slide.get('id')}: no evidence")
    check_record(checks, "slide_evidence_links", "fail" if link_errors else "pass", link_errors)

    out_of_bounds: list[dict[str, Any]] = []
    small_fonts: list[dict[str, Any]] = []
    overflow_warnings: list[dict[str, Any]] = []
    missing_notes: list[dict[str, Any]] = []
    notes_similarity_issues: list[dict[str, Any]] = []
    slide_records: list[dict[str, Any]] = []
    tolerance = 9144  # 0.01 inch
    for index, slide in enumerate(prs.slides, start=1):
        visible_parts: list[str] = []
        minimum_font = None
        for shape in slide.shapes:
            if shape.left < -tolerance or shape.top < -tolerance or shape.left + shape.width > prs.slide_width + tolerance or shape.top + shape.height > prs.slide_height + tolerance:
                out_of_bounds.append({"slide": index, "shape": shape.name, "box_in": [inches(shape.left), inches(shape.top), inches(shape.width), inches(shape.height)]})
            if getattr(shape, "has_text_frame", False):
                visible_parts.append(shape.text)
                sizes = []
                for paragraph in shape.text_frame.paragraphs:
                    for run in paragraph.runs:
                        if run.font.size:
                            point = float(run.font.size.pt)
                            sizes.append(point)
                            minimum_font = point if minimum_font is None else min(minimum_font, point)
                            if args.min_font_pt and point < args.min_font_pt:
                                small_fonts.append({"slide": index, "shape": shape.name, "size_pt": point, "text": run.text[:120]})
                if shape.text.strip() and shape.width > 0 and shape.height > 0:
                    point = max(sizes) if sizes else 18.0
                    width_points = float(shape.width) / 12700.0
                    height_points = float(shape.height) / 12700.0
                    chars_per_line = max(1.0, width_points / (0.52 * point))
                    estimated_lines = 0
                    for paragraph in shape.text_frame.paragraphs:
                        estimated_lines += max(1, math.ceil(len(paragraph.text) / chars_per_line))
                    capacity = max(1.0, height_points / (1.18 * point))
                    if estimated_lines > capacity * 1.18:
                        overflow_warnings.append({"slide": index, "shape": shape.name, "estimated_lines": estimated_lines, "estimated_capacity": round(capacity, 2), "basis": "heuristic only; inspect rendered slide"})
        notes = ""
        try:
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
                notes = slide.notes_slide.notes_text_frame.text.strip()
        except Exception as exc:
            missing_notes.append({"slide": index, "issue": f"notes unreadable: {exc}"})
        visible = "\n".join(visible_parts)
        notes_for_similarity = re.split(r"\nEvidence:\s*", notes, maxsplit=1)[0]
        similarity = verify_notes_similarity(visible, notes_for_similarity)
        if not notes:
            missing_notes.append({"slide": index, "issue": "missing notes"})
        elif similarity >= 0.90:
            notes_similarity_issues.append({"slide": index, "issue": "notes nearly duplicate visible text", "similarity": round(similarity, 3)})
        slide_records.append({"slide": index, "title": deck_title(slide), "notes_characters": len(notes), "notes_visible_similarity": round(similarity, 3), "minimum_explicit_font_pt": minimum_font})
    check_record(checks, "shape_bounds", "warn" if out_of_bounds else "pass", out_of_bounds)
    check_record(checks, "minimum_font", "warn" if small_fonts else "pass", {"threshold_pt": args.min_font_pt, "instances": small_fonts})
    check_record(checks, "text_overflow_heuristic", "warn" if overflow_warnings else "pass", overflow_warnings)
    check_record(checks, "speaker_notes_presence", "fail" if missing_notes else "pass", missing_notes)
    check_record(checks, "speaker_notes_nonduplicative", "warn" if notes_similarity_issues else "pass", notes_similarity_issues)

    pdf = output_dir / "presentation.pdf"
    previews = sorted((output_dir / "previews").glob("slide-*.png")) if (output_dir / "previews").is_dir() else []
    render_report_path = output_dir / "render_report.json"
    render_report = read_json(render_report_path) if render_report_path.exists() else {}
    deck_hash_current = render_report.get("deck_sha256") == current_deck_hash
    pdf_hash_current = pdf.exists() and render_report.get("pdf_sha256") == sha256(pdf)
    recorded_preview_hashes = render_report.get("preview_sha256", {})
    preview_hashes_current = len(previews) == len(prs.slides) and all(
        recorded_preview_hashes.get(path.name) == sha256(path) for path in previews
    )
    declared_pdf_pages = render_report.get("pdf_metadata", {}).get("Pages")
    pdf_page_count_current = declared_pdf_pages is not None and int(declared_pdf_pages) == len(prs.slides)
    render_current = deck_hash_current and pdf_hash_current and preview_hashes_current and pdf_page_count_current
    check_record(checks, "real_render_current", "pass" if render_current else "fail", {
        "pdf_exists": pdf.exists(), "preview_count": len(previews), "slide_count": len(prs.slides),
        "render_report_matches_deck_sha256": deck_hash_current,
        "render_report_matches_pdf_sha256": pdf_hash_current,
        "render_report_matches_every_preview_sha256": preview_hashes_current,
        "pdf_page_count_matches": pdf_page_count_current,
    })

    visual_path = output_dir / "visual_review.json"
    visual_exists = visual_path.exists()
    if visual_exists:
        visual_review = read_json(visual_path)
    else:
        visual_review = {"status": "not_recorded", "reviewed_slides": [], "unreviewed_slides": list(range(1, len(prs.slides) + 1)), "issues": [], "unresolved_critical_issues": ["Create visual_review.json only after actually viewing rendered slides."]}
    visual_errors = []
    if visual_exists:
        visual_errors.extend(validate_with_jsonschema(visual_review, read_json(schema_dir / "visual_review.schema.json"), "visual_review"))
    reviewed = set(visual_review.get("reviewed_slides", []))
    unreviewed = set(visual_review.get("unreviewed_slides", []))
    all_slides = set(range(1, len(prs.slides) + 1))
    if reviewed & unreviewed:
        visual_errors.append(f"reviewed/unreviewed overlap: {sorted(reviewed & unreviewed)}")
    if reviewed | unreviewed != all_slides:
        visual_errors.append("reviewed and unreviewed slides do not partition the final deck")
    if visual_review.get("status") == "complete" and unreviewed:
        visual_errors.append("complete visual review still lists unreviewed slides")
    if visual_review.get("reviewed_render_deck_sha256") != current_deck_hash:
        visual_errors.append("visual review deck SHA-256 does not match the current PPTX")
    unresolved_blocking_issues = [
        issue for issue in visual_review.get("issues", [])
        if isinstance(issue, dict) and not issue.get("resolved") and issue.get("severity") in {"critical", "major"}
    ]
    if unresolved_blocking_issues:
        visual_errors.append(f"Unresolved critical/major visual issues: {len(unresolved_blocking_issues)}")
    if visual_review.get("unresolved_critical_issues"):
        visual_errors.append("unresolved_critical_issues is nonempty")
    visual_complete = visual_review.get("status") == "complete" and not visual_errors
    check_record(checks, "visual_review_current_and_consistent", "pass" if visual_complete else ("fail" if visual_exists else "warn"), visual_errors)

    result_path = output_dir / "result.json"
    result = read_json(result_path) if result_path.exists() else {}
    expected_case_id = infer_case_id(case)
    check_record(checks, "result_case_id", "pass" if result.get("case_id") == expected_case_id else "fail", {"expected": expected_case_id, "actual": result.get("case_id")})
    check_record(checks, "plan_evidence_case_id", "pass" if plan.get("case_id") == expected_case_id and evidence.get("case_id") == expected_case_id else "fail", {"expected": expected_case_id, "plan": plan.get("case_id"), "evidence": evidence.get("case_id")})
    contract = nested_value(case, "output_contract")
    all_fields, required_fields = contract_field_names(contract)
    contract_errors = []
    if all_fields:
        missing_fields = [field for field in all_fields if field not in result]
        null_required = [field for field in required_fields if result.get(field) is None]
        if missing_fields:
            contract_errors.append({"missing_declared_fields": missing_fields})
        if null_required:
            contract_errors.append({"null_required_fields": null_required})
    is_json_schema = isinstance(contract, dict) and any(key in contract for key in ("$schema", "type", "properties", "required", "allOf", "anyOf", "oneOf", "$ref"))
    if is_json_schema:
        try:
            contract_errors.extend(validate_with_jsonschema(result, contract, "result"))
        except Exception as exc:
            contract_errors.append(f"Contract validation failed: {type(exc).__name__}: {exc}")
    check_record(checks, "original_output_contract", "fail" if contract_errors else "pass", contract_errors)

    acknowledged_warnings = set(visual_review.get("acknowledged_automated_warning_ids", []))
    unacknowledged_warnings = [check["id"] for check in checks if check["status"] == "warn" and check["id"] not in acknowledged_warnings]
    if result.get("status") == "complete":
        blocking_failures = [check["id"] for check in checks if check["status"] == "fail"]
        if blocking_failures or unacknowledged_warnings or not visual_complete:
            detail = {
                "blocking_failures": blocking_failures,
                "unacknowledged_warnings": unacknowledged_warnings,
                "visual_complete": visual_complete,
            }
            check_record(checks, "complete_requirements", "fail", detail)
            result["status"] = "partial"
            if contract_allows_generic_field(contract, "uncertainty"):
                result.setdefault("uncertainty", [])
                if isinstance(result["uncertainty"], list):
                    result["uncertainty"].append("verify automatically downgraded complete to partial because required checks or current full-slide visual review were not satisfied; see verification_report.json")
            write_json(result_path, result)
            append_jsonl(output_dir / "change_log.jsonl", {
                "timestamp": utc_now(), "object": "result.json", "action": "automatic_status_downgrade",
                "reason": "A complete result must satisfy contract, evidence, render, and current visual-review gates",
                "result": detail,
            })

    failures = [check for check in checks if check["status"] == "fail"]
    warnings = [check for check in checks if check["status"] == "warn"]
    overall = "fail" if failures else ("warn" if warnings or not visual_complete else "pass")
    report = {
        "case_id": expected_case_id, "created_at": utc_now(), "status": overall,
        "deck_sha256": current_deck_hash, "automated_checks": checks,
        "slide_records": slide_records, "visual_review": visual_review, "result_status": result.get("status"),
        "summary": {"failures": len(failures), "warnings": len(warnings), "visual_review_complete": visual_complete, "unacknowledged_warnings": unacknowledged_warnings},
        "boundary": "Automated geometry, schema, and identifier checks do not certify scientific correctness or presentation quality. Visual and source review remain required.",
    }
    write_json(args.report, report)
    print(json.dumps({"status": overall, "failures": len(failures), "warnings": len(warnings), "visual_review_complete": visual_complete, "report": str(args.report)}, ensure_ascii=False))
    return 1 if failures else 0


def record_invocation(args: argparse.Namespace, started: float, returncode: int, error: str | None = None) -> None:
    output_dir = None
    if args.command == "init":
        output_dir = Path(args.output).resolve()
    elif args.command == "build":
        output_dir = Path(args.output).resolve().parent
    elif args.command in {"render", "verify"}:
        output_dir = Path(args.output_dir).resolve()
    if output_dir is None and Path("/app/output").is_dir():
        output_dir = Path("/app/output")
    if output_dir is None or not output_dir.is_dir():
        return
    record_path = output_dir / "run_record.json"
    record = read_json(record_path) if record_path.exists() else {"commands": []}
    record.setdefault("commands", []).append({
        "timestamp": utc_now(), "duration_seconds": round(time.time() - started, 3),
        "command": args.command, "argv": sys.argv, "returncode": returncode,
        "error": error,
    })
    record["last_command"] = args.command
    record["last_returncode"] = returncode
    write_json(record_path, record)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True)

    command = subparsers.add_parser("init", help="Inventory actual inputs and write honest partial outputs")
    command.add_argument("--input", required=True)
    command.add_argument("--work", required=True)
    command.add_argument("--output", required=True)
    command.set_defaults(func=command_init)

    command = subparsers.add_parser("inspect-deck", help="Inspect actual masters, layouts, placeholders, slides, and fonts")
    command.add_argument("--source-deck", required=True)
    command.add_argument("--report", required=True)
    command.set_defaults(func=command_inspect_deck)

    command = subparsers.add_parser("extract-pdf", help="Extract layout text and per-page text using pdftotext")
    command.add_argument("--pdf", required=True)
    command.add_argument("--out", required=True)
    command.add_argument("--timeout", type=int, default=90)
    command.set_defaults(func=command_extract_pdf)

    command = subparsers.add_parser("render-page", help="Render one physical PDF page with provenance")
    command.add_argument("--pdf", required=True)
    command.add_argument("--page", type=int, required=True)
    command.add_argument("--dpi", type=int, default=180)
    command.add_argument("--out", required=True)
    command.add_argument("--timeout", type=int, default=90)
    command.set_defaults(func=command_render_page)

    command = subparsers.add_parser("crop", help="Crop a normalized region from a rendered source page")
    command.add_argument("--pdf", required=True)
    command.add_argument("--page", type=int, required=True)
    command.add_argument("--box", required=True, help="Normalized left,top,right,bottom")
    command.add_argument("--dpi", type=int, default=220)
    command.add_argument("--out", required=True)
    command.add_argument("--manifest", required=True)
    command.add_argument("--source-id", required=True)
    command.add_argument("--evidence-id", required=True)
    command.add_argument("--locator", required=True)
    command.add_argument("--timeout", type=int, default=90)
    command.set_defaults(func=command_crop)

    command = subparsers.add_parser("build", help="Build an editable deck from an explicit evidence-linked plan")
    command.add_argument("--plan", required=True)
    command.add_argument("--evidence", required=True)
    command.add_argument("--source-deck", required=True)
    command.add_argument("--output", required=True)
    command.add_argument("--report", required=True)
    command.add_argument("--schema-dir", default=str(Path(__file__).resolve().parent.parent / "schemas"))
    command.set_defaults(func=command_build)

    command = subparsers.add_parser("render", help="Export current PPTX to PDF and real PNG previews")
    command.add_argument("--deck", required=True)
    command.add_argument("--output-dir", required=True)
    command.add_argument("--preview-dir", required=True)
    command.add_argument("--dpi", type=int, default=120)
    command.add_argument("--timeout", type=int, default=120)
    command.set_defaults(func=command_render)

    command = subparsers.add_parser("verify", help="Verify contract, evidence links, PPTX integrity, notes, geometry, and current render")
    command.add_argument("--case", required=True)
    command.add_argument("--plan", required=True)
    command.add_argument("--evidence", required=True)
    command.add_argument("--deck", required=True)
    command.add_argument("--output-dir", required=True)
    command.add_argument("--report", required=True)
    command.add_argument("--constraints", default=None)
    command.add_argument("--schema-dir", default=str(Path(__file__).resolve().parent.parent / "schemas"))
    command.add_argument("--min-font-pt", type=float, default=10)
    command.set_defaults(func=command_verify)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    started = time.time()
    returncode = 2
    error_message = None
    try:
        returncode = int(args.func(args))
        return returncode
    except Exception as exc:
        error_message = f"{type(exc).__name__}: {exc}"
        returncode = 2
        print(json.dumps({"status": "error", "error_type": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return returncode
    finally:
        try:
            record_invocation(args, started, returncode, error_message)
        except Exception as record_error:
            print(f"Warning: could not append run_record.json: {record_error}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
