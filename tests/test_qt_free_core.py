"""The core and app run completely without Qt: nothing in STORM imports PyQt6
or qt_compat."""
import ast

import settings

ROOT = settings.PROJECT_DIR

_SKIPPED = (".claude/", ".git/", "headless/build/", "web/replay/_")


def _imports_qt(path) -> list[str]:
    tree = ast.parse(path.read_text("utf-8"), str(path))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        found += [n for n in names if n.split(".")[0] in ("PyQt6", "qt_compat")]
    return found


def test_nothing_imports_qt():
    offenders = {}
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(_SKIPPED):
            continue
        found = _imports_qt(path)
        if found:
            offenders[rel] = found
    assert offenders == {}
