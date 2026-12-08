"""Compile source without writing caches and check runtime imports and fixture shape."""

import ast
from pathlib import Path
import sys

from gtm_intelligence.contracts import Policy, read_json
from gtm_intelligence.evaluation import Suite

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = {"argparse", "collections", "copy", "dataclasses", "datetime", "hashlib", "json",
           "math", "pathlib", "re", "sqlite3", "sys", "tempfile", "typing", "unicodedata", "uuid"}


def main():
    paths = sorted(path for folder in ("gtm_intelligence", "tests", "tools")
                   for path in (ROOT / folder).glob("*.py"))
    for path in paths:
        relative = path.relative_to(ROOT)
        content = path.read_bytes()
        compile(content, str(relative), "exec")
        if relative.parts[0] != "gtm_intelligence":
            continue
        tree = ast.parse(content, filename=str(relative))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [imported.name.split(".")[0] for imported in node.names]
            if isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module.split(".")[0]]
            for name in names:
                if name not in RUNTIME | {"__future__"} or name not in sys.stdlib_module_names:
                    raise SystemExit(f"Unexpected runtime import {name} in {relative}")

    policy = Policy.parse(read_json(ROOT / "fixtures/policy.json"))
    suite = Suite.parse(read_json(ROOT / "fixtures/cases.json"))
    print(f"PASS: {len(paths)} Python files compile without cache writes")
    print("PASS: runtime imports limited to package and allowlisted standard library")
    print(f"PASS: suite {suite.version} with {len(suite.cases)} cases, policy {policy.policy_version}")


if __name__ == "__main__":
    main()
