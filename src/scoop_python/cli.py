"""Use the same PEP 517 frontend as Python projects calling python -m build."""

import argparse
import subprocess
import sys


def main() -> int:
    parser = argparse.ArgumentParser(prog="scoop-python")
    build = parser.add_subparsers(required=True).add_parser("build", help="build a native wheel")
    build.add_argument("project", nargs="?", default=".")
    build.add_argument("-o", "--outdir")
    build.add_argument("--no-isolation", action="store_true", help="use installed build tools")
    options = parser.parse_args()
    cmd = [sys.executable, "-m", "build", "--wheel"]
    if options.outdir:
        cmd += ["--outdir", options.outdir]
    if options.no_isolation:
        cmd.append("--no-isolation")
    return subprocess.run([*cmd, options.project], check=False).returncode
