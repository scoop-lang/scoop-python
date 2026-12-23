"""Hatchling wheel build hook for ordinary and C-exporting Scoop libraries."""

import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from hatchling.builders.hooks.plugin.interface import BuildHookInterface
from hatchling.plugin import hookimpl

from .bindings import check_bridge, declarations, generate, identifier
from .generate import write_python
from .native import collect
from .project import prepare


def build_package(config: dict, root: Path, stage: Path) -> tuple[Path, str]:
    package = stage / "python" / identifier(config.get("module"))
    record, selected = prepare(config, root, stage / "cone")
    header = Path(record["header"])
    library = Path(record["output"])
    runtime, tag = collect(library, record["target"], package)
    if selected is None:
        exports = declarations(header, config.get("exports"))
        generate(package, library.name, runtime, exports)
    else:
        python_io = config.get("io") == "python"
        check_bridge(header, host=not python_io and any(f.io for f in selected))
        write_python(package, library.name, runtime, selected, python_io=python_io)
    shutil.copyfile(Path(__file__).with_name("_loader.py"), package / "_loader.py")
    # Official sysroots keep the runtime index under lib/<target>/runtime.
    notices = Path(record["runtime_index"]).parents[3] / "share/licenses/Scoop"
    for license_file in ("LICENSE-MIT", "LICENSE-APACHE"):
        shutil.copyfile(notices / license_file, package / "_native" / license_file)
    return package, f"py3-none-{tag}"


class ScoopBuildHook(BuildHookInterface):
    PLUGIN_NAME = "scoop"

    def initialize(self, version, build_data):
        if self.target_name != "wheel" or version != "standard":
            raise ValueError("Scoop requires a standard wheel build")
        self.stage = TemporaryDirectory(prefix="scoop-python-")
        try:
            package, tag = build_package(self.config, Path(self.root), Path(self.stage.name))
            build_data["tag"] = tag
            build_data["pure_python"] = False
            build_data["force_include"][str(package)] = package.name
        except BaseException:
            self.stage.cleanup()
            raise

    def finalize(self, version, build_data, artifact_path):
        self.stage.cleanup()


@hookimpl
def hatch_register_build_hook():
    return ScoopBuildHook
