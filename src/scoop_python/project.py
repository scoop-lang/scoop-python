"""Build the exact library, then query it from the generated consumer Cone."""

import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path

from .bindings import identifier
from .generate import write_cone
from .model import functions


def _run(command):
    result = subprocess.run(command, text=True, capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError(f"{' '.join(map(str, command))} failed\n{result.stderr}{result.stdout}")
    return result


def _build(driver, cone, kind, extra=()):
    options = ["--emit-slib"] if kind == "artifact" else ["--link-mode", "dynamic"]
    result = _run(
        [driver, "build", cone, "--release", *options, *extra, "--message-format", "json"]
    )
    for line in reversed(result.stderr.splitlines()):
        if line.startswith("{"):
            record = json.loads(line)
            if record.get("kind") == kind and record.get("schema") == 2:
                return record
    raise ValueError(f"{cone}: expected a Scoop {kind} build record (schema 2)")


def _dependency(record, path):
    c = record["coordinate"]
    name = c["group"] + ":" + c["name"]
    version = json.dumps("=" + c["version"])
    return f"{json.dumps(name)} = {{version = {version}, artifact = {json.dumps(str(path))}}}"


def _consumer(root, module, build):
    src = root / "src"
    src.mkdir(parents=True)
    (src / "bridge.scoop").write_text("package scoopy.bridge\n", encoding="utf-8")
    c = build["root"]["coordinate"]
    manifest = [
        "schema = 1",
        "[cone]",
        'group = "scoopy"',
        f'name = "python-{module.replace("_", "-")}"',
        f"version = {json.dumps(c['version'])}",
        'kind = "dynamic-library"',
        "[dependencies]",
        _dependency(build["root"], build["output"]),
    ]
    search = root / "dependencies"
    search.mkdir()
    args = ["--target", build["target"], "--cone-path", str(search)]
    for dep in build["dependencies"]:
        key = dep["coordinate"]
        group, name = key["group"], key["name"]
        artifact = Path(dep["path"]).resolve()
        if (group, name) == ("scoop", "scoop.core"):
            args.extend(["--sysroot", str(artifact.parents[2])])
            continue
        # PM's exact-artifact layout lets the consumer resolve transitive
        # dependencies without changing their visibility or querying a registry.
        link = search / group / name / key["version"] / "cone.slib"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(artifact)
        if group == "scoop" and name in {"scoop.std", "scoop.asyncio", "scoop.platform"}:
            manifest.append(_dependency(dep, artifact))
    (root / "Cone.toml").write_text("\n".join(manifest) + "\n", encoding="utf-8")
    return args


def _query(server, root, build, args, entries):
    c = build["root"]["coordinate"]
    provider = ":".join(c[key] for key in ("group", "name", "version"))
    command = [
        server,
        "query",
        "exports",
        root / "src/bridge.scoop",
        "--project",
        root,
        "--purpose",
        "production",
        "--provider",
        provider,
        "--format",
        "json",
        *args,
    ]
    if entries != "*":
        if not isinstance(entries, list) or not entries:
            raise ValueError("exports must be a nonempty list of public paths or '*'")
        for entry in entries:
            path = entry.get("path") if isinstance(entry, dict) else entry
            if not isinstance(path, str) or not all(p.isidentifier() for p in path.split(".")):
                raise ValueError(f"expected an import path in exports, got {path!r}")
            command.extend(["--name", path])
    reply = json.loads(_run(command).stdout)
    if reply["schema"] != 2 or reply["status"] not in ("ok", "empty"):
        raise ValueError(
            f"cannot determine exports of {provider}: {reply['diagnostics']} {reply['messages']}"
        )
    result = reply["result"]
    if result["target"] != build["target"] or result["provider"] != provider:
        raise ValueError("scoop-lsp selected a different target or provider")
    return result


def project_config(root):
    manifest = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    try:
        return manifest["tool"]["hatch"]["build"]["targets"]["wheel"]["hooks"]["scoop"]
    except KeyError:
        raise ValueError("missing [tool.hatch.build.targets.wheel.hooks.scoop]") from None


def prepare(config, root, work, *, inspect_only=False):
    if config.get("io", "native") not in ("native", "python"):
        raise ValueError("io must be 'native' or 'python'")
    python_io = config.get("io") == "python"
    driver = config.get("driver") or os.environ.get("SCOOP_DRIVER", "scoop")
    cone = (root / config.get("cone", ".")).resolve()
    if cone.is_dir():
        cone = cone / "Cone.toml"
    kind = tomllib.loads(cone.read_text(encoding="utf-8"))["cone"]["kind"]
    if kind == "dynamic-library":
        if python_io:
            raise ValueError("io = 'python' requires an ordinary Scoop library")
        if inspect_only:
            raise ValueError("export inspection requires an ordinary library")
        return _build(driver, cone.parent, kind), None
    if kind != "library":
        raise ValueError(f"{cone}: expected library or dynamic-library, got {kind}")
    module = identifier(config.get("module"))
    built = _build(driver, cone.parent, "artifact")
    if python_io:
        target = built["target"]
        if not target.endswith(("-apple-darwin", "-unknown-linux-gnu")):
            raise ValueError(
                f"Python asyncio I/O requires a macOS or Linux glibc target, got {target}"
            )
        if not any(
            d["coordinate"]["group"] == "scoop" and d["coordinate"]["name"] == "scoop.asyncio"
            for d in built["dependencies"]
        ):
            raise ValueError("io = 'python' requires a dependency on scoop:scoop.asyncio")
    args = _consumer(work, module, built)
    sibling = Path(shutil.which(driver) or driver).with_name("scoop-lsp")
    server = (
        config.get("lsp")
        or os.environ.get("SCOOP_LSP")
        or (sibling if sibling.is_file() else "scoop-lsp")
    )
    entries = "*" if inspect_only else config.get("exports")
    result = _query(server, work, built, args, entries)
    if inspect_only:
        return result, None
    selected = functions(result, entries)
    if python_io and not any(f.suspend for f in selected):
        raise ValueError("io = 'python' requires at least one suspend export")
    write_cone(work / "src", selected, python_io=python_io)
    return _build(driver, work, "dynamic-library", args), selected
