"""Every package the app imports is declared: beta.53 nearly shipped without rapidfuzz, which
the development environment had only because another tool brought it."""

import ast
import re
import sys
import tomllib
from importlib.metadata import packages_distributions
from pathlib import Path

ROOT = Path(__file__).parents[1]
# A declared package always installs these itself.
BROUGHT_BY = {
    "anyio": "fastapi",
    "mcp_types": "mcp",
    "pydantic": "fastapi",
    "shiboken6": "pyside6",
    "socks": "requests",
    "sockshandler": "requests",
    "starlette": "fastapi",
}


def key(name: str) -> str:
    return re.sub(r"[-_.]+", "-", re.split(r"[\s\[<>=!~;]", name, maxsplit=1)[0]).lower()


def test_every_imported_package_is_declared():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    lists = [project["dependencies"], *project["optional-dependencies"].values()]
    declared = {key(name) for names in lists for name in names}
    shipped_by = packages_distributions()
    missing = {}
    for path in (ROOT / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                modules = [node.module]
            else:
                continue
            for module in {name.partition(".")[0] for name in modules}:
                if module in sys.stdlib_module_names or module == "torrentlinker":
                    continue
                if BROUGHT_BY.get(module) in declared:
                    continue
                if not {key(name) for name in [module, *shipped_by.get(module, [])]} & declared:
                    missing[module] = path.name
    assert missing == {}
