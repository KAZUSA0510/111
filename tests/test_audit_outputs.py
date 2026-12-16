#!/usr/bin/env python3
"""Reproducible temporary-file tests for audit_outputs.py."""

import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / "scripts" / "audit_outputs.py"
def png_bytes(width, height):
    def chunk(kind, payload):
        return (struct.pack(">I", len(payload)) + kind + payload
                + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF))

    scanlines = b"".join(b"\x00" + b"\xFF\xFF\xFF" * width for _ in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b""))


def svg_document(figure, first_node, second_node, first_label):
    return """<svg xmlns="http://www.w3.org/2000/svg" width="240" height="120" viewBox="0 0 240 120">
  <g id="{figure}">
    <g data-node-id="{first_node}"><rect x="10" y="20" width="90" height="60" rx="8" fill="#DCEAF7" stroke="#285A84"/><text x="25" y="55" font-family="Arial" font-size="16">{first_label}</text></g>
    <g data-node-id="{second_node}"><rect x="140" y="20" width="90" height="60" rx="8" fill="#DCEAF7" stroke="#285A84"/><text x="150" y="55" font-family="Arial" font-size="16">25 °C</text></g>
    <path d="M100 50 L140 50" stroke="#52616B" fill="none"/>
    <g data-asset-id="cell"><circle cx="185" cy="90" r="8" fill="#D47A2A"/></g>
  </g>
</svg>
""".format(figure=figure, first_node=first_node, second_node=second_node, first_label=first_label)


class AuditOutputsTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="series-skill-test-")
        self.root = Path(self.temporary.name)
        self.output = self.root / "output"
        self.output.mkdir()
        (self.output / "figures").mkdir()
        self.case_path = self.root / "case.json"
        self.spec_path = self.root / "series_spec.json"
        self._write_valid_case()

    def tearDown(self):
        self.temporary.cleanup()

    def _write_valid_case(self):
        figure_files = []
        result_figures = []
        spec_figures = []
        for figure_id, first_node, second_node, label in (
            ("figure-a", "a1", "a2", "Control"),
            ("figure-b", "b1", "b2", "Treatment"),
        ):
            svg_path = "figures/{}.svg".format(figure_id)
            png_path = "figures/{}.png".format(figure_id)
            (self.output / svg_path).write_text(
                svg_document(figure_id, first_node, second_node, label), encoding="utf-8"
            )
            (self.output / png_path).write_bytes(png_bytes(240, 120))
            figure_files.extend([svg_path, png_path])
            result_figures.append({"figure_id": figure_id, "svg": svg_path, "png": png_path})
            spec_figures.append({
                "figure_id": figure_id,
                "svg": svg_path,
                "png": png_path,
                "orientation": "landscape",
                "node_ids": [first_node, second_node],
                "node_count": 2,
                "preserve_text": [label, "25 °C"],
                "asset_counts": {"cell": 1},
            })
        contract = {
            "type": "object",
            "required": ["case_id", "figures", "asset_mapping", "style_config"],
            "properties": {
                "case_id": {"type": "string"},
                "figures": {
                    "type": "array",
                    "minItems": 2,
                    "items": {
                        "type": "object",
                        "required": ["figure_id", "svg", "png"],
                        "properties": {
                            "figure_id": {"type": "string"},
                            "svg": {"type": "string"},
                            "png": {"type": "string"},
                        },
                    },
                },
                "asset_mapping": {"type": "string"},
                "style_config": {"type": "string"},
            },
            "required_files": figure_files + ["asset_mapping.json", "style_config.json", "result.json"],
        }
        case = {"case_id": "selftest", "output_contract": contract}
        result = {
            "case_id": "selftest",
            "figures": result_figures,
            "asset_mapping": "asset_mapping.json",
            "style_config": "style_config.json",
        }
        spec = {
            "case_id": "selftest",
            "asset_mapping_path": "asset_mapping.json",
            "style_config_path": "style_config.json",
            "validate_asset_hashes": True,
            "validate_style_config": True,
            "validate_binding_targets": True,
            "figures": spec_figures,
        }
        asset_source = self.root / "cell-source.png"
        asset_source.write_bytes(png_bytes(8, 8))
        asset_mapping = {
            "case_id": "selftest",
            "assets": [{
                "asset_id": "cell",
                "source_path": str(asset_source),
                "sha256": hashlib.sha256(asset_source.read_bytes()).hexdigest(),
                "bindings": [
                    {"figure_id": "figure-a", "node_id": "a1", "instance_count": 1},
                    {"figure_id": "figure-b", "node_id": "b1", "instance_count": 1},
                ],
            }],
        }
        style_config = {
            "case_id": "selftest",
            "canvas": {"background": "#FFFFFF"},
            "palette": {"primary": "#DCEAF7"},
            "typography": {"font_family": "Arial"},
            "shape": {"stroke_width_px": 2},
            "icons": {"scaling": "uniform"},
            "connectors": {"stroke_width_px": 2},
            "layout": {"node_gap_px": 32},
        }
        self.case_path.write_text(json.dumps(case), encoding="utf-8")
        self.spec_path.write_text(json.dumps(spec), encoding="utf-8")
        (self.output / "asset_mapping.json").write_text(json.dumps(asset_mapping), encoding="utf-8")
        (self.output / "style_config.json").write_text(json.dumps(style_config), encoding="utf-8")
        (self.output / "result.json").write_text(json.dumps(result), encoding="utf-8")

    def run_audit(self):
        process = subprocess.run(
            [sys.executable, str(AUDIT), "--case", str(self.case_path), "--output", str(self.output),
             "--spec", str(self.spec_path)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            report = json.loads(process.stdout)
        except json.JSONDecodeError:
            self.fail("audit did not emit JSON; stderr={}; stdout={}".format(process.stderr, process.stdout))
        return process.returncode, report

    def test_valid_two_figure_series_passes(self):
        code, report = self.run_audit()
        self.assertEqual(0, code, report)
        self.assertEqual("pass", report["status"])
        self.assertEqual(2, len(report["figures"]))
        self.assertEqual(7, len(report["checked_files"]))

    def test_missing_png_fails(self):
        (self.output / "figures" / "figure-b.png").unlink()
        code, report = self.run_audit()
        self.assertEqual(1, code)
        self.assertTrue(any("missing file" in error and "figure-b.png" in error for error in report["errors"]))

    def test_scientific_text_node_and_asset_changes_fail(self):
        path = self.output / "figures" / "figure-a.svg"
        text = path.read_text(encoding="utf-8")
        text = text.replace(">Control</text>", ">control</text>")
        text = text.replace('data-node-id="a2"', "")
        text = text.replace('data-asset-id="cell"', 'data-asset-id="other"')
        path.write_text(text, encoding="utf-8")
        code, report = self.run_audit()
        self.assertEqual(1, code)
        joined = "\n".join(report["errors"])
        self.assertIn("preserved text missing or altered", joined)
        self.assertIn("expected 2 nodes", joined)
        self.assertIn("asset 'cell' expected 1 instances", joined)

    def test_missing_contract_field_and_path_traversal_fail(self):
        result_path = self.output / "result.json"
        result = json.loads(result_path.read_text(encoding="utf-8"))
        del result["style_config"]
        result["figures"][0]["svg"] = "../escape.svg"
        result_path.write_text(json.dumps(result), encoding="utf-8")
        code, report = self.run_audit()
        self.assertEqual(1, code)
        joined = "\n".join(report["errors"])
        self.assertIn("missing required field 'style_config'", joined)
        self.assertIn("parent traversal is not allowed", joined)

    def test_malformed_svg_fails(self):
        (self.output / "figures" / "figure-a.svg").write_text("<svg><g></svg>", encoding="utf-8")
        code, report = self.run_audit()
        self.assertEqual(1, code)
        self.assertTrue(any("Invalid or unparseable SVG" in error for error in report["errors"]))

    def test_non_object_result_fails(self):
        (self.output / "result.json").write_text("[]", encoding="utf-8")
        code, report = self.run_audit()
        self.assertEqual(1, code)
        self.assertTrue(any("result.json root must be an object" in error for error in report["errors"]))

    def test_local_ref_schema_is_enforced(self):
        case = json.loads(self.case_path.read_text(encoding="utf-8"))
        contract = case["output_contract"]
        figure_schema = contract["properties"]["figures"]["items"]
        contract["$defs"] = {"figure": figure_schema}
        contract["properties"]["figures"]["items"] = {"$ref": "#/$defs/figure"}
        self.case_path.write_text(json.dumps(case), encoding="utf-8")
        result_path = self.output / "result.json"
        result = json.loads(result_path.read_text(encoding="utf-8"))
        result["figures"][0] = {}
        result_path.write_text(json.dumps(result), encoding="utf-8")
        code, report = self.run_audit()
        self.assertEqual(1, code)
        joined = "\n".join(report["errors"])
        self.assertIn("result.figures[0]: missing required field 'figure_id'", joined)
        self.assertIn("result.figures[0]: missing required field 'svg'", joined)

    def test_raster_only_svg_fails(self):
        (self.output / "figures" / "figure-a.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="120" viewBox="0 0 240 120">'
            '<image href="data:image/png;base64,AAAA" width="240" height="120"/></svg>', encoding="utf-8"
        )
        code, report = self.run_audit()
        self.assertEqual(1, code)
        self.assertTrue(any("raster-only SVG wrapper" in error for error in report["errors"]))

    def test_svg_png_aspect_ratio_mismatch_fails(self):
        (self.output / "figures" / "figure-b.png").write_bytes(png_bytes(120, 240))
        code, report = self.run_audit()
        self.assertEqual(1, code)
        self.assertTrue(any("does not match PNG aspect ratio" in error for error in report["errors"]))

    def test_asset_mapping_instance_count_fails(self):
        path = self.output / "asset_mapping.json"
        mapping = json.loads(path.read_text(encoding="utf-8"))
        mapping["assets"][0]["bindings"][0]["instance_count"] = 2
        path.write_text(json.dumps(mapping), encoding="utf-8")
        code, report = self.run_audit()
        self.assertEqual(1, code)
        self.assertTrue(any("asset mapping figure-a" in error and "expected 1, mapped 2" in error
                            for error in report["errors"]))

    def test_ref_sibling_required_fields_are_enforced(self):
        case = json.loads(self.case_path.read_text(encoding="utf-8"))
        required_files = case["output_contract"]["required_files"]
        case["output_contract"] = {
            "$ref": "#/$defs/base",
            "required": ["figures"],
            "$defs": {"base": {"type": "object", "properties": {"case_id": {"type": "string"}}}},
            "required_files": required_files,
        }
        self.case_path.write_text(json.dumps(case), encoding="utf-8")
        (self.output / "result.json").write_text(json.dumps({"case_id": "selftest"}), encoding="utf-8")
        code, report = self.run_audit()
        self.assertEqual(1, code)
        self.assertTrue(any("missing required field 'figures'" in error for error in report["errors"]))

    def test_malformed_spec_and_asset_id_return_json_errors(self):
        mapping_path = self.output / "asset_mapping.json"
        mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
        mapping["assets"][0]["asset_id"] = {"not": "a-string"}
        mapping_path.write_text(json.dumps(mapping), encoding="utf-8")
        code, report = self.run_audit()
        self.assertEqual(1, code)
        self.assertTrue(any("string asset_id" in error for error in report["errors"]))
        self.spec_path.write_text(json.dumps({"case_id": "selftest", "figures": None}), encoding="utf-8")
        code, report = self.run_audit()
        self.assertEqual(1, code)
        self.assertTrue(any("figures' must be an array" in error for error in report["errors"]))

    def test_unknown_asset_binding_node_fails(self):
        path = self.output / "asset_mapping.json"
        mapping = json.loads(path.read_text(encoding="utf-8"))
        mapping["assets"][0]["bindings"][0]["node_id"] = "does-not-exist"
        path.write_text(json.dumps(mapping), encoding="utf-8")
        code, report = self.run_audit()
        self.assertEqual(1, code)
        self.assertTrue(any("unknown node_id" in error for error in report["errors"]))

    def test_empty_png_pixel_stream_fails(self):
        def chunk(kind, payload):
            return (struct.pack(">I", len(payload)) + kind + payload
                    + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF))

        header = struct.pack(">IIBBBBB", 240, 120, 8, 2, 0, 0, 0)
        invalid = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                   + chunk(b"IDAT", zlib.compress(b"")) + chunk(b"IEND", b""))
        (self.output / "figures" / "figure-a.png").write_bytes(invalid)
        code, report = self.run_audit()
        self.assertEqual(1, code)
        self.assertTrue(any("pixel stream ends before all scanlines" in error for error in report["errors"]))

    def test_png_only_orientation_and_dimensions_are_checked(self):
        spec = json.loads(self.spec_path.read_text(encoding="utf-8"))
        spec["figures"][0].pop("svg")
        spec["figures"][0]["png_width"] = 99
        spec["figures"][0]["png_height"] = 199
        self.spec_path.write_text(json.dumps(spec), encoding="utf-8")
        (self.output / "figures" / "figure-a.png").write_bytes(png_bytes(100, 200))
        code, report = self.run_audit()
        self.assertEqual(1, code)
        self.assertTrue(any("expected landscape orientation, got 100x200" in error
                            for error in report["errors"]))
        joined = "\n".join(report["errors"])
        self.assertIn("expected png_width 99, got 100", joined)
        self.assertIn("expected png_height 199, got 200", joined)


if __name__ == "__main__":
    unittest.main(verbosity=2)
