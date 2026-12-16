#!/usr/bin/env python3
"""Temporary-file tests for render_svg.py; no image is stored in the Skill."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RENDER = ROOT / "scripts" / "render_svg.py"
SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="240" height="120" viewBox="0 0 240 120">
<rect width="240" height="120" fill="#FFFFFF"/>
<g data-node-id="input"><rect x="10" y="25" width="90" height="60" rx="8" fill="#DCEAF7" stroke="#285A84"/><text x="30" y="60" font-family="DejaVu Sans" font-size="16">Input</text></g>
<path d="M100 55 L140 55" stroke="#52616B"/>
<g data-node-id="output"><rect x="140" y="25" width="90" height="60" rx="8" fill="#DCEAF7" stroke="#285A84"/><text x="150" y="60" font-family="DejaVu Sans" font-size="16">Output</text></g>
</svg>
"""


def renderer_available():
    return bool(
        shutil.which("rsvg-convert") or shutil.which("inkscape") or shutil.which("magick")
        or shutil.which("convert") or importlib.util.find_spec("cairosvg")
    )


class RenderSvgTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="series-render-test-")
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    @unittest.skipUnless(renderer_available(), "no supported SVG renderer is available")
    def test_real_renderer_produces_valid_png(self):
        source = self.root / "input.svg"
        output = self.root / "output.png"
        source.write_text(SVG, encoding="utf-8")
        process = subprocess.run(
            [sys.executable, str(RENDER), str(source), str(output)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.assertEqual(0, process.returncode, process.stderr)
        report = json.loads(process.stdout)
        self.assertEqual("rendered", report["status"])
        self.assertEqual((240, 120), (report["width"], report["height"]))
        data = output.read_bytes()
        self.assertEqual(b"\x89PNG\r\n\x1a\n", data[:8])
        self.assertEqual(b"IHDR", data[12:16])
        self.assertEqual(240, int.from_bytes(data[16:20], "big"))
        self.assertEqual(120, int.from_bytes(data[20:24], "big"))

    def test_invalid_svg_fails_without_placeholder(self):
        source = self.root / "broken.svg"
        output = self.root / "broken.png"
        source.write_text("<svg><g></svg>", encoding="utf-8")
        process = subprocess.run(
            [sys.executable, str(RENDER), str(source), str(output)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.assertNotEqual(0, process.returncode)
        self.assertFalse(output.exists())

    def test_renderer_failure_removes_stale_preview(self):
        source = self.root / "input.svg"
        output = self.root / "stale.png"
        source.write_text(SVG, encoding="utf-8")
        output.write_bytes(b"stale-preview")
        environment = dict(os.environ)
        environment["PATH"] = ""
        process = subprocess.run(
            [sys.executable, str(RENDER), str(source), str(output), "--renderer", "imagemagick"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=environment,
        )
        self.assertEqual(1, process.returncode)
        self.assertFalse(output.exists())
        report = json.loads(process.stderr)
        self.assertTrue(report["stale_output_removed"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
