"""Manage a Scoop library's Python package with one PEP 517 build path."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from importlib.metadata import version
from pathlib import Path

from .hook import build_package
from .model import scoop_type, select
from .project import prepare, project_config
from .scaffold import initialize


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {version('scoop-python')}"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, description in (
        ("new", "create a library, bindings and tests in a new directory"),
        ("init", "add Python packaging to a library or initialize this directory"),
        ("inspect", "list public functions from scoop-lsp"),
        ("generate", "save the generated Scoop and importable Python bindings"),
        ("check", "compile and validate the wheel without installing it"),
        ("build", "build a native wheel"),
        ("sdist", "package the source distribution"),
        ("develop", "install a freshly built wheel into a Python environment"),
        ("test", "run Scoop tests and Python tests against a fresh installation"),
        ("publish", "build and upload distributions using Twine"),
    ):
        command = commands.add_parser(name, help=description)
        if name == "new":
            command.add_argument("project", type=Path)
        else:
            command.add_argument("project", type=Path, nargs="?", default=Path("."))
        if name in ("new", "init"):
            command.add_argument("--name", help="distribution name")
            command.add_argument("--module", help="Python import name")
            command.add_argument("--group", default="local", help="group for a new Scoop library")
            if name == "init":
                command.add_argument(
                    "--export",
                    dest="exports",
                    action="append",
                    help="public import path or C name (repeatable)",
                )
        elif name == "generate":
            command.add_argument("-o", "--outdir", type=Path, help="empty output directory")
        elif name == "inspect":
            command.add_argument(
                "--json", action="store_true", help="emit the complete scoop/exports result"
            )
        else:
            isolation = command.add_mutually_exclusive_group()
            isolation.add_argument(
                "--isolation",
                action="store_true",
                help="install build requirements in an isolated environment",
            )
            isolation.add_argument(
                "--no-isolation",
                action="store_false",
                dest="isolation",
                help="use installed build tools (default)",
            )
            command.set_defaults(isolation=False)
        if name in ("build", "sdist", "publish"):
            command.add_argument("-o", "--outdir", type=Path)
        if name in ("build", "publish"):
            policy = command.add_mutually_exclusive_group()
            policy.add_argument(
                "--manylinux",
                metavar="POLICY",
                help="audit and repair a Linux wheel for auto or a specific manylinux tag",
            )
            if name == "publish" and sys.platform == "linux":
                policy.add_argument(
                    "--no-manylinux",
                    dest="manylinux",
                    action="store_const",
                    const=None,
                    help="keep the native Linux wheel and its system library dependencies",
                )
                command.set_defaults(manylinux="auto")
        if name in ("develop", "test"):
            command.add_argument("-i", "--python", help="Python executable")
        if name == "publish":
            command.add_argument("--repository-url", help="repository URL for Twine")
            command.add_argument(
                "--dry-run", action="store_true", help="build and check artifacts without uploading"
            )
    return parser


def _build(root, out, kind, isolation, manylinux=None):
    if manylinux and sys.platform != "linux":
        raise ValueError("--manylinux requires a Linux build host")
    # Build in an empty directory so old wheels never enter a publish or install.
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scoopy-build-") as tmp:
        # The frontend's default builds the wheel from the new sdist. This
        # catches missing sources before either artifact reaches the index.
        command = [sys.executable, "-m", "build", "--outdir", tmp]
        if kind != "publish":
            command.append(f"--{kind}")
        if not isolation:
            command.append("--no-isolation")
        subprocess.run([*command, root], check=True)
        kinds = ["sdist", "wheel"] if kind == "publish" else [kind]
        artifacts = []
        for item in kinds:
            files = list(Path(tmp).glob("*.whl" if item == "wheel" else "*.tar.gz"))
            if len(files) != 1:
                raise ValueError(f"expected one {item} from the build, got {files}")
            if item == "wheel" and manylinux:
                dest = Path(tmp) / "repaired"
                subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "auditwheel",
                        "repair",
                        "--plat",
                        manylinux,
                        "--wheel-dir",
                        dest,
                        files[0],
                    ],
                    check=True,
                )
                files = list(dest.glob("*-manylinux*.whl"))
                if len(files) != 1:
                    raise ValueError("auditwheel did not produce one manylinux wheel")
            artifacts.extend(files)
        return [Path(shutil.move(file, out / file.name)) for file in artifacts]


def _check(wheel, module):
    with tempfile.TemporaryDirectory(prefix="scoopy-import-") as folder:
        with zipfile.ZipFile(wheel) as archive:
            archive.extractall(folder)
        code = "import importlib, sys; sys.path.insert(0, sys.argv[1]); importlib.import_module(sys.argv[2])"
        subprocess.run(
            [sys.executable, "-I", "-S", "-c", code, folder, module], cwd=folder, check=True
        )


def _environment(root, explicit):
    if explicit:
        return explicit
    prefix = os.environ.get("VIRTUAL_ENV") or os.environ.get("CONDA_PREFIX")
    if prefix:
        return Path(prefix) / "bin/python"
    if (root / ".venv/bin/python").is_file():
        return root / ".venv/bin/python"
    if sys.prefix != sys.base_prefix:
        return sys.executable
    raise ValueError("activate a virtual environment or specify --python")


def _install(wheel, python, *, requirements=None):
    if shutil.which("uv"):
        command = [
            "uv",
            "pip",
            "install",
            "--python",
            python,
            "--reinstall-package",
            wheel.name.split("-")[0],
        ]
    else:
        command = [python, "-m", "pip", "install", "--force-reinstall"]
    if requirements is not None:
        command.extend(["-r", requirements])
    subprocess.run([*command, wheel], check=True)


def _test(root, config, options, tmp):
    cone = (root / config.get("cone", ".")).resolve()
    if cone.is_file():
        cone = cone.parent
    if (cone / "tests").is_dir():
        driver = config.get("driver") or os.environ.get("SCOOP_DRIVER", "scoop")
        subprocess.run([driver, "test", cone, "--release"], check=True)
    [wheel] = _build(root, tmp, "wheel", options.isolation)
    env = tmp / "env"
    subprocess.run([options.python or sys.executable, "-m", "venv", env], check=True)
    python = env / "bin/python"
    tests = root / "python-tests"
    requirements = tests / "requirements.txt"
    _install(wheel, python, requirements=requirements if requirements.is_file() else None)
    if tests.is_dir():
        command = ["-m", "unittest", "discover", "-s", tests]
    else:
        command = ["-c", f"import importlib; importlib.import_module({config['module']!r})"]
    subprocess.run([python, "-I", *command], check=True, cwd=tmp)


def _inspect(root, config, tmp, raw):
    result, _ = prepare(config, root, tmp, inspect_only=True)
    if raw:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    for group in result["items"]:
        for f in group["candidates"]:
            try:
                item = select(group, {"path": group["path"], "id": f["id"]})
            except ValueError as exc:
                print(f"{exc} [{f['id']}]")
            else:
                types = ", ".join(scoop_type(p.spec) for p in item.params)
                print(f"{item.path}({types}) -> {item.signature(stub=True)} [{f['id']}]")


def _execute(options):
    root = options.project.resolve()
    command = options.command
    if command in ("new", "init"):
        return initialize(
            root,
            new=command == "new",
            name=options.name,
            module=options.module,
            group=options.group,
            exports=getattr(options, "exports", None),
        )
    config = project_config(root)
    if command == "generate":
        out = (options.outdir or root / "build" / "scoopy").resolve()
        out.mkdir(parents=True, exist_ok=True)
        if any(out.iterdir()):
            raise ValueError(f"output directory must be empty: {out}")
        package, tag = build_package(config, root, out)
        source = out / "cone/src/bridge.scoop"
        if source.exists():
            driver = config.get("driver") or os.environ.get("SCOOP_DRIVER", "scoop")
            subprocess.run([driver, "fmt", source], check=True)
            print(f"Scoop bindings: {source}")
        print(f"Python package ({tag}): {package}")
        return
    if command in ("build", "sdist", "publish"):
        out = options.outdir or root / "dist"
        kind = "wheel" if command == "build" else command
        artifacts = _build(root, out, kind, options.isolation, getattr(options, "manylinux", None))
        if command != "publish":
            print(artifacts[0])
            return
        _check(artifacts[1], config["module"])
        if options.dry_run:
            for path in artifacts:
                print(f"Would upload {path}")
            return
        upload = [sys.executable, "-m", "twine", "upload"]
        if options.repository_url:
            upload.extend(["--repository-url", options.repository_url])
        subprocess.run([*upload, *artifacts], check=True)
        return
    with tempfile.TemporaryDirectory(prefix="scoopy-") as folder:
        tmp = Path(folder)
        if command == "inspect":
            _inspect(root, config, tmp, options.json)
        elif command == "test":
            _test(root, config, options, tmp)
        else:
            [wheel] = _build(root, tmp, "wheel", options.isolation)
            if command == "develop":
                _install(wheel, _environment(root, options.python))
            else:
                _check(wheel, config["module"])
                print(f"Checked {wheel.name}")


def main():
    options = _parser().parse_args()
    try:
        _execute(options)
    except subprocess.CalledProcessError as error:
        return error.returncode
    except (ValueError, KeyError, RuntimeError, OSError) as error:
        print(f"scoopy: {error}", file=sys.stderr)
        return 1
    return 0
