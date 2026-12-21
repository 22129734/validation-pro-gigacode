"""List files eligible for a source transfer package."""

from __future__ import annotations

from pathlib import Path


_EXCLUDED_PARTS = {".git", ".venv", "venv", "__pycache__", "models", "weights", "cache", "real_data", "local_data", "outputs"}
_EXCLUDED_SUFFIXES = (".log", ".sqlite", ".sqlite3", ".db")
_EXCLUDED_NAMES = {"VALIDATION_PRO_CODEX_START.md"}


def eligible_files(root: str | Path) -> tuple[str, ...]:
    root = Path(root)
    files = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if (
            any(part in _EXCLUDED_PARTS for part in relative.parts)
            or relative.parts[0] in {".codex", "prompts"}
            or path.name in _EXCLUDED_NAMES
            or path.suffix.lower() in _EXCLUDED_SUFFIXES
        ):
            continue
        files.append(relative.as_posix())
    return tuple(sorted(files))


if __name__ == "__main__":
    import sys
    print("\n".join(eligible_files(sys.argv[1] if len(sys.argv) > 1 else ".")))
