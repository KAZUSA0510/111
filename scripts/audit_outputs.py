#!/usr/bin/env python3
"""Audit scientific figure-series outputs against a case contract.

Uses only the Python standard library. This tool checks machine-verifiable
requirements; visual and semantic review remains necessary.
"""

import argparse
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

FILE_EXTENSIONS = {
    ".svg", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".json",
    ".yaml", ".yml", ".csv", ".txt", ".html", ".pdf",
}
PATH_KEYS = {
    "path", "file", "file_path", "filepath", "svg", "svg_path", "png",
    "png_path", "preview", "preview_path", "image", "image_path",
    "asset_mapping", "asset_map", "style_config", "configuration",
}
PATH_KEY_SUFFIXES = ("_path", "_file", "_svg", "_png", "_preview")
FILE_COLLECTION_KEYS = {
    "files", "required_files", "outputs", "required_outputs", "artifacts",
    "figures", "previews", "images",
}
REQUIRED_FIELD_KEYS = {
    "required_fields", "result_required_fields", "mandatory_fields",
}


class Audit:
    def __init__(self, output_root):
        self.output_root = output_root
        self.errors = []
        self.warnings = []
        self.checked_files = []
        self.figures = []
        self._checked = set()
        self._svg_cache = {}
        self.png_dimensions = {}

    def error(self, message):
        if message not in self.errors:
            self.errors.append(message)

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def resolve(self, raw_path, context):
        if not isinstance(raw_path, str) or not raw_path.strip():
            self.error("{}: empty output path".format(context))
            return None
        raw_path = raw_path.strip()
        if "://" in raw_path:
            self.error("{}: URL is not a local output file: {}".format(context, raw_path))
            return None
        candidate = Path(raw_path)
        if candidate.is_absolute():
            try:
                candidate = candidate.resolve()
                candidate.relative_to(self.output_root)
            except (ValueError, OSError):
                self.error("{}: path is outside /app/output: {}".format(context, raw_path))
                return None
        else:
            if any(part == ".." for part in candidate.parts):
                self.error("{}: parent traversal is not allowed: {}".format(context, raw_path))
                return None
            candidate = self.output_root / candidate
        try:
            resolved = candidate.resolve()
            resolved.relative_to(self.output_root)
        except (ValueError, OSError):
            self.error("{}: resolved path is outside output root: {}".format(context, raw_path))
            return None
        return resolved

    def display(self, path):
        try:
            return str(path.relative_to(self.output_root))
        except ValueError:
            return str(path)

    def check_file(self, path, context):
        if path is None:
            return
        key = str(path)
        if key in self._checked:
            return
        self._checked.add(key)
        name = self.display(path)
        if not path.is_file():
            self.error("{}: missing file {}".format(context, name))
            return
        if path.stat().st_size == 0:
            self.error("{}: empty file {}".format(context, name))
            return
        self.checked_files.append(name)
        suffix = path.suffix.lower()
        if suffix == ".png":
            self.check_png(path, name)
        elif suffix in {".jpg", ".jpeg"}:
            self.check_jpeg(path, name)
        elif suffix == ".svg":
            self.parse_svg(path, name)
        elif suffix == ".json":
            try:
                json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                self.error("{}: invalid UTF-8 JSON {}: {}".format(context, name, exc))

    def check_png(self, path, name):
        try:
            data = path.read_bytes()
        except OSError as exc:
            self.error("Cannot read {}: {}".format(name, exc))
            return
        if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
            self.error("Invalid PNG signature or IHDR: {}".format(name))
            return
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        if width <= 0 or height <= 0:
            self.error("PNG has invalid dimensions: {}".format(name))
            return
        offset = 8
        idat_parts = []
        ihdr_payload = None
        saw_iend = False
        try:
            while offset < len(data):
                if offset + 12 > len(data):
                    raise ValueError("truncated PNG chunk")
                length = int.from_bytes(data[offset:offset + 4], "big")
                chunk_type = data[offset + 4:offset + 8]
                end = offset + 12 + length
                if end > len(data):
                    raise ValueError("truncated PNG chunk payload")
                payload = data[offset + 8:offset + 8 + length]
                expected_crc = int.from_bytes(data[offset + 8 + length:end], "big")
                actual_crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
                if actual_crc != expected_crc:
                    raise ValueError("CRC mismatch in " + chunk_type.decode("ascii", "replace"))
                if chunk_type == b"IHDR":
                    if ihdr_payload is not None:
                        raise ValueError("duplicate IHDR")
                    ihdr_payload = payload
                if chunk_type == b"IDAT":
                    idat_parts.append(payload)
                if chunk_type == b"IEND":
                    saw_iend = True
                    if length != 0:
                        raise ValueError("non-empty IEND")
                    break
                offset = end
            if not saw_iend or not idat_parts or ihdr_payload is None:
                raise ValueError("missing IHDR, IEND, or IDAT")
            pixel_stream = zlib.decompress(b"".join(idat_parts))
            validate_png_pixel_stream(ihdr_payload, pixel_stream)
        except (ValueError, zlib.error) as exc:
            self.error("PNG structure/decompression check failed for {}: {}".format(name, exc))
            return
        self.png_dimensions[str(path)] = (width, height)

    def check_jpeg(self, path, name):
        try:
            with path.open("rb") as handle:
                if handle.read(2) != b"\xff\xd8":
                    self.error("Invalid JPEG signature: {}".format(name))
        except OSError as exc:
            self.error("Cannot read {}: {}".format(name, exc))

    def parse_svg(self, path, name):
        key = str(path)
        if key in self._svg_cache:
            cached = self._svg_cache[key]
            if cached is None:
                self.error("Invalid or unparseable SVG: {}".format(name))
            return cached
        try:
            root = ET.parse(str(path)).getroot()
        except (OSError, ET.ParseError) as exc:
            self.error("Invalid or unparseable SVG {}: {}".format(name, exc))
            self._svg_cache[key] = None
            return None
        if local_name(root.tag) != "svg":
            self.error("Root element is not <svg>: {}".format(name))
            self._svg_cache[key] = None
            return None
        self._svg_cache[key] = root
        elements = list(root.iter())
        has_raster_image = any(local_name(el.tag) == "image" for el in elements)
        editable_tags = {"text", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "use"}
        has_editable_graphics = any(local_name(el.tag) in editable_tags for el in elements)
        if has_raster_image and not has_editable_graphics:
            self.error("{} is a raster-only SVG wrapper; editable scientific structure is required".format(name))
        elif has_raster_image:
            self.warn("{} contains embedded/linked raster <image>; confirm that semantic text and diagram structure remain editable".format(name))
        for element in elements:
            for attr, value in element.attrib.items():
                if local_name(attr) == "href" and value and not value.startswith(("#", "data:")):
                    self.warn("{} has external asset reference {}; verify portable delivery".format(name, value))
        return root

    def record_figure(self, figure_id, svg_path, root):
        texts = []
        fonts = set()
        colors = set()
        assets = {}
        node_ids = []
        for element in root.iter():
            tag = local_name(element.tag)
            if tag == "text":
                text = " ".join("".join(element.itertext()).split())
                if text:
                    texts.append(text)
            if "data-node-id" in element.attrib:
                node_ids.append(element.attrib["data-node-id"])
            asset_id = element.attrib.get("data-asset-id")
            if asset_id:
                assets[asset_id] = assets.get(asset_id, 0) + 1
            for prop in ("font-family", "fill", "stroke"):
                values = [element.attrib.get(prop)]
                style = element.attrib.get("style", "")
                match = re.search(r"(?:^|;)\s*" + re.escape(prop) + r"\s*:\s*([^;]+)", style)
                if match:
                    values.append(match.group(1))
                for value in values:
                    if not value:
                        continue
                    value = value.strip()
                    if prop == "font-family":
                        fonts.add(value)
                    elif value.lower() != "none" and not value.startswith("url("):
                        colors.add(value.lower())
        width, height = svg_dimensions(root)
        self.figures.append({
            "figure_id": figure_id,
            "svg": self.display(svg_path),
            "width": width,
            "height": height,
            "text_elements": len(texts),
            "marked_node_count": len(node_ids),
            "marked_asset_counts": assets,
            "font_families": sorted(fonts),
            "presentation_colors": sorted(colors),
        })
        return {
            "texts": texts,
            "node_ids": node_ids,
            "assets": assets,
            "width": width,
            "height": height,
        }


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def normalize_text(value):
    return " ".join((value or "").split())


def parse_length(value):
    if value is None:
        return None
    match = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(?:px|pt|mm|cm|in)?\s*$", value)
    return float(match.group(1)) if match else None


def svg_dimensions(root):
    view_box = root.attrib.get("viewBox") or root.attrib.get("viewbox")
    if view_box:
        parts = re.split(r"[\s,]+", view_box.strip())
        if len(parts) == 4:
            try:
                width, height = float(parts[2]), float(parts[3])
                if width > 0 and height > 0:
                    return width, height
            except ValueError:
                pass
    return parse_length(root.attrib.get("width")), parse_length(root.attrib.get("height"))


def validate_png_pixel_stream(ihdr, pixel_stream):
    if len(ihdr) != 13:
        raise ValueError("IHDR payload must contain 13 bytes")
    width = int.from_bytes(ihdr[0:4], "big")
    height = int.from_bytes(ihdr[4:8], "big")
    bit_depth, color_type, compression, filter_method, interlace = ihdr[8:13]
    channels_by_type = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    allowed_depths = {
        0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8},
        4: {8, 16}, 6: {8, 16},
    }
    if width <= 0 or height <= 0:
        raise ValueError("zero image dimension")
    if color_type not in channels_by_type or bit_depth not in allowed_depths.get(color_type, set()):
        raise ValueError("invalid PNG color type/bit depth combination")
    if compression != 0 or filter_method != 0 or interlace not in {0, 1}:
        raise ValueError("unsupported PNG compression/filter/interlace method")
    if interlace == 0:
        passes = [(0, 0, 1, 1)]
    else:
        passes = [
            (0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
            (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2),
        ]
    cursor = 0
    channels = channels_by_type[color_type]
    for x_start, y_start, x_step, y_step in passes:
        pass_width = (width - x_start + x_step - 1) // x_step if width > x_start else 0
        pass_height = (height - y_start + y_step - 1) // y_step if height > y_start else 0
        if pass_width <= 0 or pass_height <= 0:
            continue
        row_bytes = (pass_width * channels * bit_depth + 7) // 8
        for _ in range(pass_height):
            if cursor >= len(pixel_stream):
                raise ValueError("pixel stream ends before all scanlines are present")
            if pixel_stream[cursor] > 4:
                raise ValueError("invalid PNG scanline filter")
            cursor += 1 + row_bytes
    if cursor != len(pixel_stream):
        raise ValueError("pixel stream length does not match IHDR dimensions")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def find_output_contract(case):
    if isinstance(case, dict) and "output_contract" in case:
        return case["output_contract"]
    if isinstance(case, dict):
        for key in ("output", "outputs", "delivery", "contract"):
            value = case.get(key)
            if isinstance(value, dict) and "output_contract" in value:
                return value["output_contract"]
    return None


def looks_like_schema(value):
    if not isinstance(value, dict):
        return False
    schema_keys = {
        "$ref", "$defs", "definitions", "allOf", "anyOf", "oneOf", "not",
        "type", "properties", "required", "items", "enum", "const",
    }
    return any(key in value for key in schema_keys)


def find_result_schema(contract):
    if not isinstance(contract, dict):
        return None
    if looks_like_schema(contract):
        return contract
    for key in ("result_schema", "result_json_schema", "result", "result_json", "metadata", "schema"):
        value = contract.get(key)
        if looks_like_schema(value):
            return value
        if isinstance(value, dict):
            for subkey in ("schema", "properties_schema"):
                if looks_like_schema(value.get(subkey)):
                    return value[subkey]
    return None


def collect_required_fields(contract):
    required = set()

    def visit(node, active=False):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in REQUIRED_FIELD_KEYS and isinstance(value, list):
                    required.update(item for item in value if isinstance(item, str))
                elif key in {"result", "result_json", "metadata", "output_contract"} or active:
                    if isinstance(value, (dict, list)):
                        visit(value, active)
    visit(contract, True)
    return sorted(required)


def is_path_key(key):
    lowered = key.lower()
    if any(token in lowered for token in ("source", "input", "reference")):
        return False
    return lowered in PATH_KEYS or lowered.endswith(PATH_KEY_SUFFIXES)


def looks_like_file(value):
    if not isinstance(value, str) or not value.strip() or "://" in value:
        return False
    if any(token in value for token in ("<", ">", "{", "}", "*")):
        return False
    return Path(value.strip()).suffix.lower() in FILE_EXTENSIONS


def collect_output_paths(node):
    paths = []

    def add(value, context):
        if looks_like_file(value):
            paths.append((value.strip(), context))

    def visit(value, key_context="", in_file_collection=False):
        if isinstance(value, str):
            if in_file_collection or is_path_key(key_context):
                add(value, key_context or "contract/result")
            return
        if isinstance(value, list):
            for item in value:
                visit(item, key_context, in_file_collection)
            return
        if isinstance(value, dict):
            for key, item in value.items():
                lowered = key.lower()
                collection = lowered in FILE_COLLECTION_KEYS
                if isinstance(item, str):
                    if is_path_key(key) or collection or in_file_collection:
                        add(item, key)
                else:
                    visit(item, key, collection or (in_file_collection and lowered not in {"properties"}))
    visit(node)
    unique = []
    seen = set()
    for path, context in paths:
        marker = (path, context)
        if marker not in seen:
            seen.add(marker)
            unique.append((path, context))
    return unique


def value_matches_type(value, expected):
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def resolve_local_reference(root_schema, reference):
    if not isinstance(reference, str) or not reference.startswith("#/"):
        raise ValueError("only local JSON Pointer $ref values are supported")
    target = root_schema
    for raw_token in reference[2:].split("/"):
        token = raw_token.replace("~1", "/").replace("~0", "~")
        if isinstance(target, dict) and token in target:
            target = target[token]
        elif isinstance(target, list) and token.isdigit() and int(token) < len(target):
            target = target[int(token)]
        else:
            raise ValueError("unresolved $ref " + reference)
    return target


def validate_schema(value, schema, path, audit, root_schema=None, ref_stack=None):
    if schema is True:
        return
    if schema is False:
        audit.error("{}: schema forbids this value".format(path))
        return
    if not isinstance(schema, dict):
        return
    if root_schema is None:
        root_schema = schema
    if ref_stack is None:
        ref_stack = tuple()
    reference = schema.get("$ref")
    if reference is not None:
        try:
            if reference in ref_stack:
                raise ValueError("circular $ref at the same validation path")
            resolved = resolve_local_reference(root_schema, reference)
            validate_schema(value, resolved, path, audit, root_schema, ref_stack + (reference,))
        except ValueError as exc:
            audit.error("{}: {}".format(path, exc))
        # JSON Schema Draft 2019-09 and later apply sibling keywords alongside $ref.
    for branch in schema.get("allOf", []):
        validate_schema(value, branch, path, audit, root_schema, ref_stack)
    for keyword, require_exactly_one in (("anyOf", False), ("oneOf", True)):
        branches = schema.get(keyword)
        if isinstance(branches, list) and branches:
            passed = 0
            for branch in branches:
                branch_audit = Audit(audit.output_root)
                validate_schema(value, branch, path, branch_audit, root_schema, ref_stack)
                if not branch_audit.errors:
                    passed += 1
            if passed == 0 or (require_exactly_one and passed != 1):
                audit.error("{}: {} matched {} schemas".format(path, keyword, passed))
    if "not" in schema:
        branch_audit = Audit(audit.output_root)
        validate_schema(value, schema["not"], path, branch_audit, root_schema, ref_stack)
        if not branch_audit.errors:
            audit.error("{}: value matches forbidden 'not' schema".format(path))
    expected_type = schema.get("type")
    if isinstance(expected_type, str) and not value_matches_type(value, expected_type):
        audit.error("{}: expected type {}, got {}".format(path, expected_type, type(value).__name__))
        return
    if isinstance(expected_type, list) and not any(value_matches_type(value, item) for item in expected_type):
        audit.error("{}: value does not match allowed types {}".format(path, expected_type))
        return
    if "enum" in schema and value not in schema["enum"]:
        audit.error("{}: value is not in enum".format(path))
    if "const" in schema and value != schema["const"]:
        audit.error("{}: value does not equal required const".format(path))
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                audit.error("{}: missing required field '{}'".format(path, key))
        properties = schema.get("properties", {})
        for key, child_schema in properties.items():
            if key in value:
                validate_schema(value[key], child_schema, "{}.{}".format(path, key), audit, root_schema, ref_stack)
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in properties:
                    audit.error("{}: additional field '{}' is forbidden".format(path, key))
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            audit.error("{}: fewer than {} items".format(path, schema["minItems"]))
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            audit.error("{}: more than {} items".format(path, schema["maxItems"]))
        if schema.get("uniqueItems") is True:
            canonical = [json.dumps(item, sort_keys=True, ensure_ascii=False) for item in value]
            if len(canonical) != len(set(canonical)):
                audit.error("{}: array items must be unique".format(path))
        if isinstance(schema.get("items"), (dict, bool)):
            for index, item in enumerate(value):
                validate_schema(item, schema["items"], "{}[{}]".format(path, index), audit, root_schema, ref_stack)
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            audit.error("{}: string is shorter than {}".format(path, schema["minLength"]))
        if "pattern" in schema:
            try:
                if re.search(schema["pattern"], value) is None:
                    audit.error("{}: string does not match required pattern".format(path))
            except re.error:
                audit.error("{}: invalid regex in contract was not checked".format(path))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            audit.error("{}: value is below minimum {}".format(path, schema["minimum"]))
        if "maximum" in schema and value > schema["maximum"]:
            audit.error("{}: value is above maximum {}".format(path, schema["maximum"]))


def validate_figure_geometry(audit, figure, figure_id, width, height, png_size):
    orientation = figure.get("orientation")
    if orientation is not None and not isinstance(orientation, str):
        audit.error("{}: orientation must be a string".format(figure_id))
        orientation = None
    if orientation and (width is None or height is None):
        audit.warn("{}: cannot verify orientation without numeric dimensions".format(figure_id))
    elif orientation == "landscape" and width <= height:
        audit.error("{}: expected landscape orientation, got {}x{}".format(figure_id, width, height))
    elif orientation == "portrait" and height <= width:
        audit.error("{}: expected portrait orientation, got {}x{}".format(figure_id, width, height))
    elif orientation == "square" and abs(width - height) > max(width, height) * 0.01:
        audit.error("{}: expected square orientation, got {}x{}".format(figure_id, width, height))
    elif orientation not in {None, "landscape", "portrait", "square"}:
        audit.warn("{}: orientation '{}' requires manual geometric review".format(figure_id, orientation))
    if png_size and width and height:
        svg_ratio = width / height
        png_ratio = png_size[0] / png_size[1]
        if abs(svg_ratio - png_ratio) / svg_ratio > 0.02:
            audit.error("{}: SVG aspect ratio {:.6g} does not match PNG aspect ratio {:.6g}".format(
                figure_id, svg_ratio, png_ratio))
    for field, actual in (("png_width", png_size[0] if png_size else None),
                          ("png_height", png_size[1] if png_size else None)):
        expected = figure.get(field)
        if expected is not None and (not isinstance(expected, int) or isinstance(expected, bool) or expected <= 0):
            audit.error("{}: {} must be a positive integer".format(figure_id, field))
        elif expected is not None and actual is not None and actual != expected:
            audit.error("{}: expected {} {}, got {}".format(figure_id, field, expected, actual))


def validate_against_spec(audit, spec):
    if not isinstance(spec, dict):
        audit.error("series spec must be a JSON object")
        return
    figures = spec.get("figures", [])
    if not isinstance(figures, list):
        audit.error("series spec 'figures' must be an array")
        return
    for index, figure in enumerate(figures):
        if not isinstance(figure, dict):
            audit.error("series spec figures[{}] must be an object".format(index))
            continue
        figure_id = str(figure.get("figure_id", "figures[{}]".format(index)))
        svg_value = figure.get("svg") or figure.get("svg_path") or figure.get("output_svg")
        png_value = figure.get("png") or figure.get("png_path") or figure.get("output_png")
        png_path = None
        if png_value:
            png_path = audit.resolve(png_value, figure_id + ".png")
            audit.check_file(png_path, figure_id + ".png")
        png_size = audit.png_dimensions.get(str(png_path)) if png_path else None
        if not svg_value:
            if figure.get("preserve_text") or figure.get("node_count") is not None:
                audit.warn("{}: no SVG path; text/node checks require manual review".format(figure_id))
            validate_figure_geometry(
                audit, figure, figure_id,
                png_size[0] if png_size else None, png_size[1] if png_size else None, png_size)
            continue
        svg_path = audit.resolve(svg_value, figure_id + ".svg")
        audit.check_file(svg_path, figure_id + ".svg")
        if svg_path is None or not svg_path.is_file():
            continue
        root = audit.parse_svg(svg_path, audit.display(svg_path))
        if root is None:
            continue
        info = audit.record_figure(figure_id, svg_path, root)
        normalized_texts = [normalize_text(text) for text in info["texts"]]
        preserve_text = figure.get("preserve_text", [])
        if not isinstance(preserve_text, list):
            audit.error("{}: preserve_text must be an array".format(figure_id))
            preserve_text = []
        for expected in preserve_text:
            expected_text = normalize_text(str(expected))
            if not any(expected_text in actual_text for actual_text in normalized_texts):
                audit.error("{}: preserved text missing or altered in SVG: {!r}".format(figure_id, expected))
        expected_count = figure.get("node_count")
        if expected_count is not None and (not isinstance(expected_count, int) or isinstance(expected_count, bool) or expected_count < 0):
            audit.error("{}: node_count must be a non-negative integer".format(figure_id))
        elif expected_count is not None and len(info["node_ids"]) != expected_count:
            audit.error("{}: expected {} nodes, found {} data-node-id markers".format(
                figure_id, expected_count, len(info["node_ids"])))
        actual_node_ids = info["node_ids"]
        if len(actual_node_ids) != len(set(actual_node_ids)):
            audit.error("{}: duplicate data-node-id markers".format(figure_id))
        expected_node_ids = figure.get("node_ids")
        if isinstance(expected_node_ids, list):
            if any(not isinstance(node_id, str) for node_id in expected_node_ids):
                audit.error("{}: node_ids must contain only strings".format(figure_id))
            expected_node_set = {node_id for node_id in expected_node_ids if isinstance(node_id, str)}
            missing = sorted(expected_node_set - set(actual_node_ids))
            unexpected = sorted(set(actual_node_ids) - expected_node_set)
            if missing:
                audit.error("{}: missing node IDs {}".format(figure_id, missing))
            if unexpected:
                audit.error("{}: unexpected node IDs {}".format(figure_id, unexpected))
        expected_assets = figure.get("asset_counts", {})
        if isinstance(expected_assets, dict):
            for asset_id, count in expected_assets.items():
                actual = info["assets"].get(asset_id, 0)
                if actual != count:
                    audit.error("{}: asset '{}' expected {} instances, found {}".format(
                        figure_id, asset_id, count, actual))
            unexpected_assets = sorted(set(info["assets"]) - set(expected_assets))
            if unexpected_assets:
                audit.error("{}: unexpected marked assets {}".format(figure_id, unexpected_assets))
        width, height = info["width"], info["height"]
        validate_figure_geometry(audit, figure, figure_id, width, height, png_size)


def find_named_path(node, names):
    if isinstance(node, dict):
        for key, value in node.items():
            if key.lower() in names and isinstance(value, str):
                return value
        for value in node.values():
            found = find_named_path(value, names)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = find_named_path(value, names)
            if found:
                return found
    return None


def load_output_json(audit, raw_path, context):
    path = audit.resolve(raw_path, context)
    audit.check_file(path, context)
    if path is None or not path.is_file():
        return None
    try:
        return load_json(path)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def collect_spec_identifiers(*values):
    identifiers = set()
    for value in values:
        if isinstance(value, dict):
            for key, item in value.items():
                if isinstance(key, str):
                    identifiers.add(key)
                if isinstance(item, str):
                    identifiers.add(item)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    identifiers.add(item)
                elif isinstance(item, dict):
                    for key in ("id", "node_id", "stage_id", "object_id", "object", "name"):
                        if isinstance(item.get(key), str):
                            identifiers.add(item[key])
    return identifiers


def validate_reusable_configs(audit, spec, result):
    if not isinstance(spec, dict):
        return
    expected = {}
    spec_figures = spec.get("figures", [])
    if not isinstance(spec_figures, list):
        spec_figures = []
    spec_by_id = {}
    for index, figure in enumerate(spec_figures):
        if isinstance(figure, dict):
            figure_id = str(figure.get("figure_id", "figures[{}]".format(index)))
            spec_by_id[figure_id] = figure
            counts = figure.get("asset_counts", {})
            if isinstance(counts, dict):
                expected[figure_id] = counts
    mapping_value = spec.get("asset_mapping_path") or find_named_path(
        result, {"asset_mapping", "asset_mapping_path", "asset_map"})
    if mapping_value:
        mapping = load_output_json(audit, mapping_value, "asset_mapping")
        if isinstance(mapping, dict):
            if mapping.get("case_id") and spec.get("case_id") and mapping["case_id"] != spec["case_id"]:
                audit.error("asset mapping case_id does not match series spec")
            assets = mapping.get("assets")
            if not isinstance(assets, list):
                if any(expected.values()):
                    audit.error("asset mapping must contain an assets array for documented cross-checks")
                else:
                    audit.warn("asset mapping has no assets array; mapping semantics require manual review")
                assets = []
            actual = {}
            for asset_index, asset in enumerate(assets or []):
                if not isinstance(asset, dict):
                    audit.error("asset mapping assets[{}] must be an object".format(asset_index))
                    continue
                asset_id = asset.get("asset_id")
                if not isinstance(asset_id, str) or not asset_id:
                    audit.error("asset mapping assets[{}] needs a non-empty string asset_id".format(asset_index))
                    continue
                if spec.get("validate_asset_hashes"):
                    digest = asset.get("sha256", "")
                    if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
                        audit.error("asset '{}': sha256 must be 64 hexadecimal characters".format(asset_id))
                    else:
                        source = asset.get("source_path")
                        source_path = Path(source) if isinstance(source, str) else None
                        if source_path and source_path.is_file():
                            computed = hashlib.sha256(source_path.read_bytes()).hexdigest()
                            if computed.lower() != digest.lower():
                                audit.error("asset '{}': source SHA-256 does not match mapping".format(asset_id))
                        elif source:
                            audit.warn("asset '{}': source file unavailable; hash not recomputed".format(asset_id))
                bindings = asset.get("bindings")
                if not isinstance(bindings, list):
                    audit.error("asset '{}': bindings must be an array".format(asset_id))
                    continue
                for binding in bindings:
                    if not isinstance(binding, dict):
                        audit.error("asset '{}': each binding must be an object".format(asset_id))
                        continue
                    figure_id = binding.get("figure_id")
                    count = binding.get("instance_count")
                    if (not isinstance(figure_id, str) or not figure_id or not isinstance(count, int)
                            or isinstance(count, bool) or count < 0):
                        audit.error("asset '{}': binding needs string figure_id and non-negative integer instance_count".format(asset_id))
                        continue
                    if spec.get("validate_binding_targets"):
                        node_id = binding.get("node_id")
                        stage_id = binding.get("stage_id")
                        object_id = binding.get("object")
                        if not any(isinstance(target, str) and target for target in (node_id, stage_id, object_id)):
                            audit.error("asset '{}' in {}: binding needs node_id, stage_id, or object".format(asset_id, figure_id))
                        figure_spec = spec_by_id.get(figure_id)
                        if figure_spec:
                            nodes = collect_spec_identifiers(figure_spec.get("node_ids"))
                            stages = collect_spec_identifiers(
                                figure_spec.get("stage_ids"), figure_spec.get("stages"), figure_spec.get("node_ids"))
                            objects = collect_spec_identifiers(figure_spec.get("object_ids"), figure_spec.get("objects"))
                            if node_id is not None and (not isinstance(node_id, str) or node_id not in nodes):
                                audit.error("asset '{}' in {}: unknown node_id {!r}".format(asset_id, figure_id, node_id))
                            if stage_id is not None and (not isinstance(stage_id, str) or stage_id not in stages):
                                audit.error("asset '{}' in {}: unknown stage_id {!r}".format(asset_id, figure_id, stage_id))
                            if object_id is not None:
                                if not isinstance(object_id, str):
                                    audit.error("asset '{}' in {}: object must be a string".format(asset_id, figure_id))
                                elif objects and object_id not in objects:
                                    audit.error("asset '{}' in {}: unknown object {!r}".format(asset_id, figure_id, object_id))
                                elif isinstance(asset.get("object"), str) and object_id != asset["object"]:
                                    audit.error("asset '{}' in {}: binding object differs from asset object".format(asset_id, figure_id))
                    actual.setdefault(figure_id, {})[asset_id] = (
                        actual.setdefault(figure_id, {}).get(asset_id, 0) + count)
            for figure_id, expected_counts in expected.items():
                actual_counts = actual.get(figure_id, {})
                for asset_id, count in expected_counts.items():
                    if actual_counts.get(asset_id, 0) != count:
                        audit.error("asset mapping {}: '{}' expected {}, mapped {}".format(
                            figure_id, asset_id, count, actual_counts.get(asset_id, 0)))
                unexpected = sorted(set(actual_counts) - set(expected_counts))
                if unexpected:
                    audit.error("asset mapping {}: unexpected assets {}".format(figure_id, unexpected))
            for figure_id in sorted(set(actual) - set(expected)):
                audit.error("asset mapping references figure absent from series spec: {}".format(figure_id))
    elif any(expected.values()):
        audit.error("series spec expects assets but no asset mapping path was provided")

    style_value = spec.get("style_config_path") or find_named_path(
        result, {"style_config", "style_config_path"})
    if style_value:
        style = load_output_json(audit, style_value, "style_config")
        if isinstance(style, dict):
            if style.get("case_id") and spec.get("case_id") and style["case_id"] != spec["case_id"]:
                audit.error("style config case_id does not match series spec")
            if spec.get("validate_style_config"):
                for field in ("canvas", "palette", "typography", "shape", "icons", "connectors", "layout"):
                    if not isinstance(style.get(field), dict) or not style[field]:
                        audit.error("style config requires a non-empty '{}' object".format(field))
                if not style.get("palette"):
                    audit.error("style config palette must define semantic colors")
                typography = style.get("typography", {})
                if isinstance(typography, dict) and not typography.get("font_family"):
                    audit.error("style config typography must record actual font_family")
    else:
        audit.warn("No style configuration path found; verify this required deliverable manually")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, type=Path, help="Path to case.json")
    parser.add_argument("--output", required=True, type=Path, help="Output root, normally /app/output")
    parser.add_argument("--spec", type=Path, help="Optional series_spec.json with text/node/asset expectations")
    parser.add_argument("--report", type=Path, help="Optional path for the JSON audit report")
    args = parser.parse_args(argv)
    output_root = args.output.resolve()
    audit = Audit(output_root)
    case = None
    result = None
    try:
        case = load_json(args.case)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        audit.error("Cannot read case JSON {}: {}".format(args.case, exc))
    result_path = output_root / "result.json"
    try:
        result = load_json(result_path)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        audit.error("Cannot read valid /app/output/result.json: {}".format(exc))
    if case is not None and not isinstance(case, dict):
        audit.error("case.json root must be an object")
    if result is not None and not isinstance(result, dict):
        audit.error("result.json root must be an object containing case_id and contract fields")
    if isinstance(case, dict) and isinstance(result, dict):
        expected_case_id = case.get("case_id")
        if "case_id" not in result:
            audit.error("result: missing required field 'case_id'")
        elif expected_case_id is not None and result.get("case_id") != expected_case_id:
            audit.error("result.case_id does not match case.json")
        contract = find_output_contract(case)
        if contract is None:
            audit.warn("No output_contract found; verify the task statement and required outputs manually")
        else:
            schema = find_result_schema(contract)
            if schema is not None:
                validate_schema(result, schema, "result", audit)
            for field in collect_required_fields(contract):
                if field not in result:
                    audit.error("result: missing contract-required field '{}'".format(field))
            for raw_path, context in collect_output_paths(contract):
                audit.check_file(audit.resolve(raw_path, "contract." + context), "contract." + context)
        for raw_path, context in collect_output_paths(result):
            audit.check_file(audit.resolve(raw_path, "result." + context), "result." + context)
    if args.spec:
        try:
            spec = load_json(args.spec)
            if isinstance(case, dict) and isinstance(spec, dict):
                if spec.get("case_id") and case.get("case_id") and spec["case_id"] != case["case_id"]:
                    audit.error("series spec case_id does not match case.json")
            validate_against_spec(audit, spec)
            validate_reusable_configs(audit, spec, result if isinstance(result, dict) else {})
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            audit.error("Cannot read series spec {}: {}".format(args.spec, exc))
    report = {
        "status": "fail" if audit.errors else "pass",
        "errors": audit.errors,
        "warnings": audit.warnings,
        "checked_files": sorted(audit.checked_files),
        "figures": audit.figures,
        "manual_review_required": [
            "scientific relationships and semantic correctness",
            "cross-figure visual consistency",
            "SVG/PNG visual equivalence",
        ],
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 1 if audit.errors else 0


if __name__ == "__main__":
    sys.exit(main())
