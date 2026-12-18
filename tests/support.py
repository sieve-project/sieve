"""Helpers shared by the test suite.

pytest puts this directory on ``sys.path`` (see ``pythonpath`` in
``pyproject.toml``), so tests import these with ``from support import ...``.
"""

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]


def write_command(path: Path, source: str) -> Path:
    """Write an executable Python script that stands in for an external tool."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{source}")
    path.chmod(0o755)
    return path


def command_env(
    directory: Path, extra: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Return the current environment with ``directory`` first on ``PATH``."""
    return {
        **os.environ,
        "PATH": str(directory) + os.pathsep + os.environ["PATH"],
        **(extra or {}),
    }


def load_module(path: Path, name: str) -> ModuleType:
    """Import a script that is not part of an installed package."""
    spec = spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def learn_from_trace(
    tmp_path: Path, trace: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run ``sieve learn --postprocess`` on a saved coordinator trace."""
    output = tmp_path / "output"
    case = output / "kustomize-controller/prune-retry/learn"
    case.mkdir(parents=True)
    (case / "sieve-server.log").write_text(trace)
    (case / "workload.log").write_text("FINISH-SIEVE-TEST\n")
    (case / "process-outcome.json").write_text('{"status":"completed","returncode":0}')
    reference = tmp_path / "oracles/kustomize-controller/prune-retry"
    reference.mkdir(parents=True)
    (reference / "mask.json").write_text("{}")
    config = tmp_path / "settings.json"
    config.write_text(
        json.dumps(
            {
                "effective_updates_pruning_enabled": False,
                "nondeterministic_pruning_enabled": False,
            }
        )
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "sieve_tool",
            "--repo",
            str(ROOT),
            "--config",
            str(config),
            "learn",
            "-c",
            "kustomize-controller",
            "-w",
            "prune-retry",
            "--output",
            str(output),
            "--oracle-root",
            str(reference.parents[1]),
            "--postprocess",
            "--no-build-oracle",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result, case


def run_metadata_workload(
    operator: str,
    output: Path,
    environment: Mapping[str, str],
    *arguments: str,
    channel: str = "labels",
    schedule: str = "settled",
) -> subprocess.CompletedProcess[str]:
    """Run one metadata workload of a profile against a fake cluster."""
    return subprocess.run(
        [
            sys.executable,
            str(ROOT / "controllers" / operator / "workloads/workload.py"),
            f"metadata-{channel}-{schedule}",
            str(output),
            "--repair-timeout",
            "3",
            "--settle-seconds",
            "0",
            *arguments,
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
