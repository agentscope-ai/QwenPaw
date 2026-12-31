# -*- coding: utf-8 -*-
"""Run scenarios in disposable workspaces and compare revisions."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CASES = ("incident", "market", "background", "release", "ppt")
PPT_VARIANTS = (
    "ppt-quote-first",
    "ppt-reject",
    "ppt-complete",
    "ppt-steer",
    "ppt-stop",
)
RELEASE_VARIANTS = ("release-steer", "release-stop", "release-timeout")


def checkout(ref, folder):
    """Read a committed Python tree without changing the working copy."""
    commit = subprocess.check_output(
        [
            "git",
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{ref}^{{commit}}",
        ],
        cwd=ROOT,
        text=True,
    ).strip()
    archive = folder / "source.zip"
    subprocess.run(
        ["git", "archive", "--format=zip", "-o", str(archive), commit, "src"],
        cwd=ROOT,
        check=True,
    )
    with zipfile.ZipFile(archive) as source:
        source.extractall(folder)
    return commit[:9]


def run(scenarios, ref=None):
    with tempfile.TemporaryDirectory(prefix="steer-") as tmp:
        folder = Path(tmp).resolve()
        revision = checkout(ref, folder) if ref else "working tree"
        src = (folder if ref else ROOT) / "src"
        env = {
            k: os.environ[k]
            for k in ("PATH", "LANG", "TMPDIR", "SYSTEMROOT")
            if k in os.environ
        }
        env.update(
            PYTHONPATH=str(src),
            HOME=tmp,
            USERPROFILE=tmp,
            QWENPAW_WORKING_DIR=str(folder / "host"),
            QWENPAW_DEPENDENCY_STATE_DIR=str(folder / "dependencies"),
            QWENPAW_TELEMETRY_DISABLED="1",
            QWENPAW_SECRET_DIR=str(folder / "secrets"),
            QWENPAW_DISABLE_KEYRING="1",
            PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring",
        )
        print(f"\n{revision} · {' / '.join(scenarios)}", flush=True)
        proc = subprocess.run(
            [sys.executable, "-B", str(HERE / "cases.py"), *scenarios],
            cwd=folder,
            env=env,
            capture_output=True,
            text=True,
            timeout=150,
        )
        if proc.returncode:
            print(proc.stdout[-2500:], proc.stderr[-5000:], file=sys.stderr)
            proc.check_returncode()
        result = json.loads(
            (folder / "result.json").read_text(encoding="utf-8"),
        )
        print("SDK", result["sdk"])
        last = None
        for case, actor, detail in result["events"]:
            if case != last:
                print(f"\n[{case}]")
                last = case
            print(f"  {actor:<11} {detail}")
        return dict(revision=revision, **result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "scenario",
        nargs="?",
        choices=(*CASES, *RELEASE_VARIANTS, *PPT_VARIANTS, "all"),
        default="all",
    )
    parser.add_argument(
        "--compare",
        metavar="REV",
        help="Run a trusted local git revision first",
    )
    parser.add_argument(
        "--trace",
        type=Path,
        help="Save Console text, controls, SDK context and formatter output",
    )
    args = parser.parse_args()
    scenarios = CASES if args.scenario == "all" else (args.scenario,)
    runs = []
    if args.compare:
        baseline = tuple(name.split("-")[0] for name in scenarios)
        runs.append(run(baseline, args.compare))
    runs.append(run(scenarios))
    if args.trace:
        args.trace.write_text(
            json.dumps(runs, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
