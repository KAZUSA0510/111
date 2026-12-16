#!/usr/bin/env python3
"""Render an SVG to a real PNG using an available local renderer.

Supported renderers: rsvg-convert, Inkscape, CairoSVG, and ImageMagick.
No renderer is installed automatically and no placeholder image is emitted
on failure.
"""

import argparse
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


def png_info(path):
    data = path.read_bytes()[:24]
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise ValueError("renderer did not produce a valid PNG signature/IHDR")
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    if width <= 0 or height <= 0:
        raise ValueError("renderer produced invalid PNG dimensions")
    return width, height


def run_command(command):
    process = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if process.returncode != 0:
        message = (process.stderr or process.stdout or "unknown renderer error").strip()
        raise RuntimeError(message[-2000:])


def render_with(name, source, destination, width, height):
    if name == "rsvg-convert":
        executable = shutil.which("rsvg-convert")
        if not executable:
            raise RuntimeError("rsvg-convert is not installed")
        command = [executable, str(source), "-o", str(destination)]
        if width:
            command.extend(["--width", str(width)])
        if height:
            command.extend(["--height", str(height)])
        run_command(command)
        return
    if name == "inkscape":
        executable = shutil.which("inkscape")
        if not executable:
            raise RuntimeError("Inkscape is not installed")
        command = [executable, str(source), "--export-type=png", "--export-filename=" + str(destination)]
        if width:
            command.append("--export-width=" + str(width))
        if height:
            command.append("--export-height=" + str(height))
        run_command(command)
        return
    if name == "cairosvg":
        if importlib.util.find_spec("cairosvg") is None:
            raise RuntimeError("Python package CairoSVG is not installed")
        import cairosvg
        options = {"url": str(source), "write_to": str(destination)}
        if width:
            options["output_width"] = width
        if height:
            options["output_height"] = height
        cairosvg.svg2png(**options)
        return
    if name == "imagemagick":
        executable = shutil.which("magick") or shutil.which("convert")
        if not executable:
            raise RuntimeError("ImageMagick (magick/convert) is not installed")
        command = [executable, str(source)]
        if width or height:
            geometry = "{}x{}!".format(width or "", height or "")
            command.extend(["-resize", geometry])
        command.append(str(destination))
        run_command(command)
        return
    raise RuntimeError("unsupported renderer: " + name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Final editable SVG")
    parser.add_argument("output", type=Path, help="PNG preview to create")
    parser.add_argument("--width", type=int, help="Optional output width in pixels")
    parser.add_argument("--height", type=int, help="Optional output height in pixels")
    parser.add_argument(
        "--renderer", choices=["auto", "rsvg-convert", "inkscape", "cairosvg", "imagemagick"], default="auto"
    )
    args = parser.parse_args(argv)
    source = args.input.resolve()
    if args.output.is_symlink():
        parser.error("output PNG must not be a symbolic link")
    destination = args.output.resolve()
    if source == destination:
        parser.error("input SVG and output PNG must be different files")
    if not source.is_file():
        parser.error("input SVG does not exist: {}".format(source))
    if args.width is not None and args.width <= 0:
        parser.error("--width must be positive")
    if args.height is not None and args.height <= 0:
        parser.error("--height must be positive")
    destination.parent.mkdir(parents=True, exist_ok=True)
    stale_output_removed = False
    if destination.exists():
        if not destination.is_file():
            parser.error("output path exists and is not a regular file")
        destination.unlink()
        stale_output_removed = True
    try:
        root = ET.parse(str(source)).getroot()
        if root.tag.rsplit("}", 1)[-1] != "svg":
            raise ValueError("root element is not <svg>")
    except (OSError, ET.ParseError, ValueError) as exc:
        parser.error("invalid input SVG: {}".format(exc))
    candidates = ["rsvg-convert", "inkscape", "cairosvg", "imagemagick"] if args.renderer == "auto" else [args.renderer]
    errors = []
    for renderer in candidates:
        handle = tempfile.NamedTemporaryFile(
            prefix=".render-", suffix=".png", dir=str(destination.parent), delete=False
        )
        temporary = Path(handle.name)
        handle.close()
        try:
            render_with(renderer, source, temporary, args.width, args.height)
            width, height = png_info(temporary)
            temporary.replace(destination)
            print(json.dumps({
                "status": "rendered",
                "renderer": renderer,
                "input": str(source),
                "output": str(destination),
                "width": width,
                "height": height,
                "bytes": destination.stat().st_size,
            }, ensure_ascii=False))
            return 0
        except Exception as exc:
            errors.append("{}: {}".format(renderer, exc))
        finally:
            if temporary.exists():
                temporary.unlink()
    print(json.dumps({
        "status": "failed",
        "error": "No renderer produced a valid PNG; install/provide one of the supported renderers",
        "stale_output_removed": stale_output_removed,
        "attempts": errors,
    }, ensure_ascii=False, indent=2), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
