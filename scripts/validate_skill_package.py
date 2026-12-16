#!/usr/bin/env python3
"""Validate the text-only Playground Skill package without network access."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ALLOWED_SUFFIXES = {".md", ".py", ".json", ".txt", ".yaml", ".yml", ".csv", ".toml"}
MAX_FILES = 50
MAX_FILE_BYTES = 500 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".")
    parser.add_argument("--allow-missing-github", action="store_true", help="For staging only; final submission requires GITHUB_URL.txt")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    errors: list[str] = []
    warnings: list[str] = []
    files: list[Path] = []

    if not root.is_dir():
        errors.append(f"Not a directory: {root}")
    else:
        for path in sorted(root.rglob("*")):
            if path.is_symlink():
                errors.append(f"Symlink forbidden: {path.relative_to(root)}")
            elif path.is_file():
                files.append(path)

    total_bytes = 0
    for path in files:
        relative = path.relative_to(root)
        size = path.stat().st_size
        total_bytes += size
        if size > MAX_FILE_BYTES:
            errors.append(f"File exceeds 500KB: {relative} ({size} bytes)")
        if path.suffix.lower() not in ALLOWED_SUFFIXES:
            errors.append(f"Non-text or unapproved suffix: {relative}")
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            errors.append(f"Not UTF-8: {relative}")
            continue
        if "\x00" in text:
            errors.append(f"NUL byte indicates binary content: {relative}")
        if re.search(r"asp_[A-Za-z0-9]{16,}", text) or re.search(r"hht_[A-Za-z0-9]{16,}", text):
            errors.append(f"Possible API credential: {relative}")
        if path.suffix == ".json":
            try:
                json.loads(text)
            except json.JSONDecodeError as exc:
                errors.append(f"Invalid JSON {relative}: {exc}")
        if path.suffix == ".py":
            try:
                compile(text, str(path), "exec")
            except SyntaxError as exc:
                errors.append(f"Python syntax error {relative}: {exc}")

    if len(files) > MAX_FILES:
        errors.append(f"Too many files: {len(files)} > {MAX_FILES}")
    if total_bytes > MAX_TOTAL_BYTES:
        errors.append(f"Package exceeds 2MB: {total_bytes} bytes")

    skill = root / "SKILL.md"
    if not skill.is_file():
        errors.append("Missing root SKILL.md")
    else:
        text = skill.read_text(encoding="utf-8")
        match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
        if not match:
            errors.append("SKILL.md lacks valid YAML frontmatter delimiters")
        else:
            frontmatter = match.group(1)
            name = re.search(r"^name:\s*([^\n]+)$", frontmatter, re.MULTILINE)
            description = re.search(r"^description:\s*([^\n]+)$", frontmatter, re.MULTILINE)
            if not name or not re.fullmatch(r"[a-z0-9-]+", name.group(1).strip()):
                errors.append("SKILL.md frontmatter needs a valid lowercase hyphenated name")
            if not description or len(description.group(1).strip()) < 30:
                errors.append("SKILL.md frontmatter needs a substantive description")

    submission = root / "SUBMISSION.md"
    if not submission.is_file():
        errors.append("Missing SUBMISSION.md")
    else:
        text = submission.read_text(encoding="utf-8")
        for heading in ("好任务", "好作品", "好效果"):
            if heading not in text:
                errors.append(f"SUBMISSION.md missing section: {heading}")

    github = root / "GITHUB_URL.txt"
    if not github.is_file():
        message = "Missing GITHUB_URL.txt"
        if args.allow_missing_github:
            warnings.append(message + " (allowed only for staging)")
        else:
            errors.append(message)
    else:
        lines = github.read_text(encoding="utf-8").splitlines()
        if not lines or not re.match(r"^https://github\.com/[^\s]+/[^\s]+", lines[0]):
            errors.append("GITHUB_URL.txt first line must be a public GitHub repository/directory/file URL")
        elif lines[0].rstrip("/") in {"https://github.com", "https://github.com/"}:
            errors.append("GITHUB_URL.txt must identify a specific work")

    report = {
        "status": "pass" if not errors else "fail",
        "root": str(root),
        "file_count": len(files),
        "total_bytes": total_bytes,
        "limits": {"files": MAX_FILES, "single_file_bytes": MAX_FILE_BYTES, "total_bytes": MAX_TOTAL_BYTES},
        "errors": errors,
        "warnings": warnings,
        "boundary": "Local checks cannot prove that a GitHub URL is publicly accessible; test it logged out before submission."
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
