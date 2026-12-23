import json
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

from scoop_python._wire import decode, encode
from scoop_python.model import functions, value_type
from scoop_python.project import prepare, project_config


class ProjectTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()

    def test_new_and_refuse_overwrite(self):
        path = self.root / "sample-project"
        subprocess.run(["scoopy", "new", path], check=True)
        self.assertEqual(project_config(path)["module"], "sample_project")
        self.assertEqual(project_config(path)["exports"][1], "local.sample_project.score")
        self.assertTrue((path / "tests/api.scoop").exists())
        self.assertTrue((path / "python-tests/test_api.py").exists())
        p = path / "src/api.scoop"
        p.write_text("unchanged")
        for action in ("new", "init"):
            process = subprocess.run(["scoopy", action, path], capture_output=True, check=False)
            self.assertNotEqual(process.returncode, 0)
            self.assertEqual(p.read_text(), "unchanged")

    def test_init_preserves_cone_and_members(self):
        manifest = '[cone]\ngroup="test"\nname="demo"\nversion="2.0.1"\nkind="library"\n'
        p = self.root / "Cone.toml"
        p.write_text(manifest)
        subprocess.run(
            ["scoopy", "init", self.root, "--module", "demo_lib", "--export", "test.demo.add"],
            check=True,
        )
        self.assertEqual(p.read_text(), manifest)
        self.assertEqual(project_config(self.root)["exports"], ["test.demo.add"])
        self.assertEqual(project_config(self.root)["module"], "demo_lib")
        meta = tomllib.loads((self.root / "pyproject.toml").read_text())
        self.assertEqual(meta["project"]["version"], "2.0.1")
        self.assertFalse((self.root / "src").exists())

    def test_io_requires_a_library_with_asyncio(self):
        work = self.root / "consumer"
        with self.assertRaisesRegex(ValueError, "io must be"):
            prepare({"io": "typo"}, self.root, work)
        config = {"module": "demo", "io": "python", "exports": "*"}
        examples = Path(__file__).resolve().parents[1] / "examples"
        with self.assertRaisesRegex(ValueError, "ordinary Scoop library"):
            prepare(config, examples / "calc", work)
        with self.assertRaisesRegex(ValueError, "scoop:scoop.asyncio"):
            prepare(config, examples / "values", work)

    def test_generate_and_invoke_bindings(self):
        project = self.root / "guest"
        subprocess.run(["scoopy", "new", project], check=True)
        subprocess.run(["scoopy", "generate", project], check=True)
        out = project / "build/scoopy"
        bridge = out / "cone/src/bridge.scoop"
        original = bridge.read_text()
        self.assertIn("import local.guest.score", original)
        self.assertIn("scoopy_start", original)
        self.assertTrue((out / "python/guest/__init__.pyi").is_file())
        script = """
import sys, asyncio
sys.path.insert(0, sys.argv[1])
import guest

async def lookup(name):
    return guest.add(len(name), 35)

assert asyncio.run(guest.score('Scoop', lookup)) == 42
"""
        subprocess.run(
            [sys.executable, "-I", "-S", "-c", script, out / "python"], check=True, cwd=self.root
        )
        repeated = subprocess.run(["scoopy", "generate", project], capture_output=True, text=True)
        self.assertIn("output directory must be empty", repeated.stderr)
        self.assertEqual(bridge.read_text(), original)

    def test_publish_dry_run_uses_sdist_and_importable_wheel(self):
        project = self.root / "示例 project"
        subprocess.run(["scoopy", "new", project, "--name", "your-scores"], check=True)
        query = subprocess.check_output(["scoopy", "inspect", project, "--json"], text=True)
        groups = {item["path"]: item["candidates"] for item in json.loads(query)["items"]}
        [score] = groups["local.your_scores.score"]
        self.assertTrue(score["suspend"])
        self.assertTrue(score["parameters"][1]["type"]["suspend"])
        out = project / "dist"
        out.mkdir()
        (out / "old.whl").touch()
        report = subprocess.check_output(["scoopy", "publish", project, "--dry-run"], text=True)
        [source] = out.glob("your_scores-*.tar.gz")
        [wheel] = out.glob("your_scores-*.whl")
        self.assertIn(f"Would upload {source}", report)
        self.assertIn(f"Would upload {wheel}", report)
        if sys.platform == "linux":
            self.assertIn("-manylinux", wheel.name)
        self.assertNotIn("old.whl", report)
        with tarfile.open(source) as archive:
            files = archive.getnames()
            self.assertTrue(any(name.endswith("/src/api.scoop") for name in files))
            self.assertFalse(any("/target/" in name or "/dist/" in name for name in files))
        with zipfile.ZipFile(wheel) as archive:
            stub = archive.read("your_scores/__init__.pyi").decode()
            self.assertIn(
                "async def score(name: str, lookup: Callable[[str], Awaitable[int]]) -> int", stub
            )
            self.assertNotIn("your_scores/_host.py", archive.namelist())
            self.assertNotIn("your_scores/_asyncio.py", archive.namelist())
            self.assertIn("your_scores/py.typed", archive.namelist())

    def test_entry_point(self):
        self.assertEqual(
            subprocess.run(
                [sys.executable, "-m", "scoop_python", "--version"], check=False
            ).returncode,
            0,
        )


class ModelTest(unittest.TestCase):
    def test_unknown_and_ambiguous(self):
        result = {"schema": 1, "items": [{"path": "demo.add", "candidates": []}]}
        with self.assertRaisesRegex(ValueError, "got 0"):
            functions(result, ["demo.add"])
        result["items"][0]["candidates"] = [{"id": "a"}, {"id": "b"}]
        with self.assertRaisesRegex(ValueError, "got 2"):
            functions(result, ["demo.add"])

    def test_user_type_not_mistaken_for_core(self):
        nominal = {
            "kind": "nominal",
            "core": False,
            "cone": "demo:lib:1.0.0",
            "path": ["demo", "Int"],
            "arguments": [],
        }
        with self.assertRaisesRegex(ValueError, "demo.Int"):
            value_type(nominal, "demo.add parameter a")

    def test_only_known_context_and_safe_monomorphic_functions(self):
        item = {
            "typeParameters": [],
            "contextParameters": [],
            "receiver": None,
            "owner": {"kind": "topLevel"},
            "safety": "safe",
            "id": "id",
            "suspend": True,
        }
        for key, value, why in (
            ("contextParameters", [{"type": {"kind": "any"}}], "context"),
            ("safety", "unsafe", "unsafe"),
            ("receiver", {"kind": "any"}, "receiver"),
            ("typeParameters", [{"name": "T"}], "generic"),
        ):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, why):
                functions(
                    {
                        "schema": 1,
                        "items": [{"path": "demo.f", "candidates": [{**item, key: value}]}],
                    },
                    "*",
                )

    def test_nested_values_and_incomplete_frames(self):
        spec = ("Map", ("String",), ("List", ("Option", ("Int",))))
        data = {"键\0": [-10, None, 0]}
        payload = encode(spec, data)
        self.assertEqual(decode(spec, payload), data)
        for broken in (payload[:-1], payload + b"x"):
            with self.assertRaises(ValueError):
                decode(spec, broken)
        for value in (False, 1.0, None):
            with self.assertRaises(TypeError):
                encode(("Int",), value)
