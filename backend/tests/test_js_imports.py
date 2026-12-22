"""Every name a browser module imports from another one is really exported there.

A missing one stops the whole page from loading, and no other test would notice.
"""
from __future__ import annotations

import re
from pathlib import Path

JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
IMPORT = re.compile(r"import\s*\{([^}]*)\}\s*from\s*'(\.[^']*)'", re.S)
EXPORT = re.compile(r"^export\s+(?:async\s+)?(?:function\*?|const|let|class)\s+([A-Za-z_$][\w$]*)", re.M)
EXPORT_LIST = re.compile(r"^export\s*\{([^}]*)\}", re.M | re.S)


def names(block: str, part: int) -> list[str]:
    """`a, b as c` → the names before (0) or after (-1) `as`."""
    block = re.sub(r"//[^\n]*", "", block)
    return [item.split(" as ")[part].strip() for item in block.split(",") if item.strip()]


def exported(path: Path) -> set[str]:
    source = path.read_text(encoding="utf-8")
    found = set(EXPORT.findall(source))
    for block in EXPORT_LIST.findall(source):
        found.update(names(block, -1))
    return found


def test_imports_match_exports():
    missing = []
    for module in sorted(JS_DIR.rglob("*.js")):
        for block, target in IMPORT.findall(module.read_text(encoding="utf-8")):
            source = (module.parent / target).resolve()
            have = exported(source)
            missing += [f"{module.name}: {name} from {target}"
                        for name in names(block, 0) if name not in have]
    assert missing == []
