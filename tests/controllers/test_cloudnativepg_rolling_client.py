"""Continuous write receipts at the public client/psql command boundary."""

import json
import shutil
import subprocess
import sys

import pytest

from support import ROOT, command_env, write_command

CLIENT = ROOT / "controllers/cloudnative-pg/workloads/rolling_client.py"


def test_client_cli_supports_operand_python_runtime():
    runtime = shutil.which("python3", path="/usr/bin:/bin")
    if runtime is None:
        pytest.skip("system Python unavailable; verify against the operand image")
    result = subprocess.run(
        [runtime, str(CLIENT), "--help"], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_writer_only_acknowledges_successful_commit_receipts(tmp_path):
    psql = tmp_path / "psql"
    write_command(
        psql,
        ""
        "import os,sys\nfrom pathlib import Path\n"
        "p=Path(os.environ['ATTEMPTS']);n=int(p.read_text())+1 if p.exists() else 1\n"
        "p.write_text(str(n))\n"
        "assert 'remote_apply' in sys.argv[-1] and 'COMMIT;' in sys.argv[-1]\n"
        "print('ACK:'+str(n))\n"
        "raise SystemExit(1 if n==2 else 0)\n",
    )
    result = subprocess.run(
        [
            sys.executable,
            str(CLIENT),
            "--stream",
            "write",
            "--host",
            "db-rw",
            "--duration",
            "0.4",
            "--interval",
            "0.02",
        ],
        env=command_env(
            tmp_path,
            {
                "ATTEMPTS": str(tmp_path / "attempts"),
            },
        ),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    records = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(records) >= 4
    assert records[0]["acknowledged"] is True
    assert records[1]["acknowledged"] is False
    assert records[1]["outcome"] == "ambiguous"
    assert records[2]["seq"] == 3
    assert records[-1]["kind"] == "terminal"
    assert all(r["ended_ns"] >= r["started_ns"] for r in records[:-1])
