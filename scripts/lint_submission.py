#!/usr/bin/env python3
"""Lint the text-only challenge submission package without external dependencies."""

import argparse
import json
import re
import sys
from pathlib import Path

ALLOWED_SUFFIXES = {
    ".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".csv", ".tex",
    ".py", ".sh", ".js", ".html", ".css", ".svg",
}
SECRET_PATTERNS = {
    "Playground token": re.compile(r"asp_[A-Za-z0-9]{16,}"),
    "OpenAI-style token": re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    "GitHub token": re.compile(r"(?:ghp_|github_pat_)[A-Za-z0-9_]{16,}"),
    "Agent key": re.compile(r"hht_[A-Za-z0-9_-]{16,}"),
    "AWS access key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Submission package root")
    parser.add_argument("--require-github", action="store_true", help="Fail if GITHUB_URL.txt is absent")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    errors = []
    warnings = []
    if not root.is_dir():
        errors.append("package root is not a directory")
        files = []
    else:
        files = sorted(path for path in root.rglob("*") if path.is_file() or path.is_symlink())
    total_bytes = 0
    text_by_path = {}
    for path in files:
        relative = path.relative_to(root)
        label = str(relative)
        if path.is_symlink():
            errors.append(label + ": symbolic links are forbidden")
            continue
        suffix = path.suffix.lower()
        if suffix not in ALLOWED_SUFFIXES and not (not suffix and path.name == "LICENSE"):
            errors.append(label + ": file type is not allowed")
            continue
        size = path.stat().st_size
        total_bytes += size
        if size > 500 * 1024:
            errors.append(label + ": exceeds 500 KB")
        try:
            text = path.read_text(encoding="utf-8")
            text_by_path[relative] = text
        except (UnicodeError, OSError) as exc:
            errors.append(label + ": not readable UTF-8 text: {}".format(exc))
            continue
        for kind, pattern in SECRET_PATTERNS.items():
            if pattern.search(text):
                errors.append(label + ": possible credential detected ({})".format(kind))
    if len(files) > 50:
        errors.append("package contains {} files; maximum is 50".format(len(files)))
    if total_bytes > 2 * 1024 * 1024:
        errors.append("package contains {} bytes; maximum is 2 MiB".format(total_bytes))
    skill_path = Path("SKILL.md")
    submission_path = Path("SUBMISSION.md")
    github_path = Path("GITHUB_URL.txt")
    if skill_path not in text_by_path:
        errors.append("missing readable root SKILL.md")
    else:
        text = text_by_path[Path("SKILL.md")]
        frontmatter = re.match(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", text, re.DOTALL)
        if not frontmatter:
            errors.append("SKILL.md: missing valid YAML frontmatter delimiters")
        else:
            metadata = frontmatter.group(1)
            if not re.search(r"^name\s*:\s*\S.*$", metadata, re.MULTILINE):
                errors.append("SKILL.md: frontmatter needs a non-empty name")
            if not re.search(r"^description\s*:\s*\S.*$", metadata, re.MULTILINE):
                errors.append("SKILL.md: frontmatter needs a non-empty description")
    if submission_path not in text_by_path:
        errors.append("missing readable root SUBMISSION.md")
    else:
        text = text_by_path[Path("SUBMISSION.md")]
        for heading in ("好任务", "好作品", "好效果"):
            if not re.search(r"^#{1,6}\s*" + re.escape(heading) + r"\s*$", text, re.MULTILINE):
                errors.append("SUBMISSION.md: missing heading " + heading)
    if github_path not in text_by_path:
        message = "missing root GITHUB_URL.txt"
        if args.require_github:
            errors.append(message)
        else:
            warnings.append(message + "; required before final submission")
    else:
        lines = text_by_path[Path("GITHUB_URL.txt")].splitlines()
        if not lines or re.match(r"^https://github\.com/[^\s/]+/[^\s/]+", lines[0].strip()) is None:
            errors.append("GITHUB_URL.txt: first line must be a public GitHub repository/directory/file URL")
        if len(lines) > 1 and lines[1].strip():
            target = Path(lines[1].strip())
            if target.is_absolute() or ".." in target.parts:
                errors.append("GITHUB_URL.txt: optional second line must be a safe relative path")
            elif not (root / target).exists():
                errors.append("GITHUB_URL.txt: second-line target does not exist in package")
    report = {
        "status": "fail" if errors else "pass",
        "root": str(root),
        "file_count": len(files),
        "total_bytes": total_bytes,
        "errors": errors,
        "warnings": warnings,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
