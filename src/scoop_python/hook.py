"""Hatchling wheel build hook for a Scoop dynamic-library Cone."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from hatchling.builders.hooks.plugin.interface import BuildHookInterface
from hatchling.plugin import hookimpl

from .bindings import declarations, generate, identifier
from .native import collect


def compile_cone(driver: str, cone: Path) -> dict:
    build = subprocess.run(
        [
            driver,
            "build",
            str(cone),
            "--release",
            "--link-mode",
            "dynamic",
            "--message-format",
            "json",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    if build.returncode:
        raise RuntimeError(f"Scoop failed to build {cone}\n{build.stderr}{build.stdout}")
    # The driver writes JSON lines on stderr, including the root build record.
    for line in reversed(build.stderr.splitlines()):
        if not line.startswith("{"):
            continue
        record = json.loads(line)
        if record.get("kind") == "dynamic-library" and record.get("schema") == 2:
            return record
    raise ValueError(f"{cone}: expected a Scoop dynamic-library build record (schema 2)")


def build_package(config: dict, root: Path, package: Path) -> str:
    driver = config.get("driver") or os.environ.get("SCOOP_DRIVER", "scoop")
    record = compile_cone(driver, (root / config.get("cone", ".")).resolve())
    exports = declarations(Path(record["header"]), config.get("exports"))
    library = Path(record["output"])
    runtime, tag = collect(library, record["target"], package)
    generate(package, library.name, runtime, exports)
    shutil.copyfile(Path(__file__).with_name("_loader.py"), package / "_loader.py")
    # Official sysroots keep the runtime index under lib/<target>/runtime.
    notices = Path(record["runtime_index"]).parents[3] / "share/licenses/Scoop"
    for license_file in ("LICENSE-MIT", "LICENSE-APACHE"):
        shutil.copyfile(notices / license_file, package / "_native" / license_file)
    return f"py3-none-{tag}"


class ScoopBuildHook(BuildHookInterface):
    PLUGIN_NAME = "scoop"

    def initialize(self, version, build_data):
        if self.target_name != "wheel" or version != "standard":
            raise ValueError("Scoop requires a standard wheel build")
        module = identifier(self.config.get("module"))
        self.stage = TemporaryDirectory(prefix="scoop-python-")
        package = Path(self.stage.name) / module
        try:
            build_data["tag"] = build_package(self.config, Path(self.root), package)
            build_data["pure_python"] = False
            build_data["force_include"][str(package)] = module
        except BaseException:
            self.stage.cleanup()
            raise

    def finalize(self, version, build_data, artifact_path):
        self.stage.cleanup()


@hookimpl
def hatch_register_build_hook():
    return ScoopBuildHook
