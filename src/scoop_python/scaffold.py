"""Create a new library or add a Hatchling wheel target to an existing Cone."""

import json
import re
import tomllib

from .bindings import identifier


def initialize(root, *, new, name, module, group, exports):
    if new and root.exists():
        raise FileExistsError(f"{root} already exists. Use scoopy init to add bindings")
    cone = root / "Cone.toml"
    existing = cone.exists()
    metadata = tomllib.loads(cone.read_text(encoding="utf-8"))["cone"] if existing else {}
    name = name or metadata.get("name", root.name)
    if not re.fullmatch("[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", name):
        raise ValueError(f"invalid distribution name {name!r}")
    module = identifier(module or re.sub("[-_.]+", "_", name.lower()))
    version = metadata.get("version", "0.1.0")
    files = {}
    if existing:
        if metadata["kind"] not in ("library", "dynamic-library"):
            raise ValueError("scoopy init requires a library Cone")
        if metadata["kind"] == "dynamic-library" and not exports:
            raise ValueError("use --export for each C entry of a dynamic-library")
    else:
        if exports:
            raise ValueError("--export requires an existing library")
        if not all(re.fullmatch("[a-z][a-z0-9_]*", segment) for segment in group.split(".")):
            raise ValueError(f"invalid Scoop group {group!r}")
        package = f"{group}.{module}"
        files["Cone.toml"] = f'''schema = 1

[cone]
group = "{group}"
name = "{name.lower().replace("_", "-")}"
version = "{version}"
kind = "library"

[test-dependencies]
"scoop:scoop.test" = "0.1.0"
'''
        files["src/api.scoop"] = f"""package {package}

public fun add(a: Int, b: Int): Int = a + b

public suspend fun score(name: String, lookup: suspend (String) -> Int): Int = lookup(name) + 2
"""
        files["tests/api.scoop"] = f"""package {package}

import scoop.test.*

@Test
private class AddTest {{
    @Test
    fun addition() {{
        assertEquals(42, add(19, 23))
    }}
}}
"""
        files["python-tests/test_api.py"] = f"""import unittest

import {module} as api


class ApiTest(unittest.IsolatedAsyncioTestCase):
    def test_add(self):
        self.assertEqual(api.add(19, 23), 42)

    async def test_score(self):
        async def lookup(name):
            return len(name)

        self.assertEqual(await api.score("Scoop", lookup), 7)
"""
        exports = [f"{package}.add", f"{package}.score"]
    files["pyproject.toml"] = f'''[build-system]
requires = ["hatchling>=1.27", "scoop-python"]
build-backend = "hatchling.build"

[project]
name = "{name}"
version = "{version}"
requires-python = ">=3.11"

[tool.hatch.build.targets.sdist]
exclude = ["/target", "/dist", "/build", "/.venv", "*/__pycache__", "*.pyc"]

[tool.hatch.build.targets.wheel]
bypass-selection = true

[tool.hatch.build.targets.wheel.hooks.scoop]
module = "{module}"
exports = {json.dumps(exports or "*", ensure_ascii=False)}
'''
    if not existing and not (root / ".gitignore").exists():
        files[".gitignore"] = "target/\nbuild/\ndist/\n.venv/\n__pycache__/\n"
    for relative in files:
        path = root / relative
        if path.exists():
            raise FileExistsError(f"refusing to overwrite {path}")
    for relative, source in files.items():
        path = root / relative
        path.parent.mkdir(exist_ok=True, parents=True)
        with path.open("x", encoding="utf-8") as file:
            file.write(source)
    print(f"Initialized {name} at {root}. Import as {module}.")
