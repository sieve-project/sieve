import json
import logging
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from sieve_tool.config import CommonConfig
from sieve_tool.paths import repository_root
from sieve_tool.process import run as run_process
from sieve_tool.runtime import runner

log = logging.getLogger(__name__)


class Reproduction(NamedTuple):
    workload: str
    plan: str
    before: Callable[[], None] | None = None
    after: Callable[[], None] | None = None


def before_reproducing_yugabyte_operator_indirect_1() -> None:
    current_crd = repository_root() / (
        "controllers/yugabyte-operator/deploy/crds/yugabyte.com_ybclusters_crd.yaml"
    )
    bkp_crd = repository_root() / (
        "controllers/yugabyte-operator/deploy/crds/yugabyte.com_ybclusters_crd.yaml.bkp"
    )
    shutil.copy(current_crd, bkp_crd)
    data = current_crd.read_text().replace("# minimum: 1", "minimum: 1")
    current_crd.write_text(data)


def after_reproducing_yugabyte_operator_indirect_1() -> None:
    current_crd = (
        "controllers/yugabyte-operator/deploy/crds/yugabyte.com_ybclusters_crd.yaml"
    )
    bkp_crd = (
        "controllers/yugabyte-operator/deploy/crds/yugabyte.com_ybclusters_crd.yaml.bkp"
    )
    shutil.move(repository_root() / bkp_crd, repository_root() / current_crd)


def before_reproducing_cassandra_operator_indirect_1() -> None:
    current_cfg = repository_root() / "controllers/cassandra-operator/config.json"
    bkp_cfg = repository_root() / "controllers/cassandra-operator/config.json.bkp"
    shutil.copy(current_cfg, bkp_cfg)
    data = json.loads(current_cfg.read_text())
    del data["cherry_pick_commits"]
    current_cfg.write_text(json.dumps(data, indent=4))
    log.info(
        "building cassandra-operator image without the fix of https://github.com/instaclustr/cassandra-operator/issues/400"
    )
    run_process(
        [
            sys.executable,
            "-m",
            "sieve_tool",
            "build",
            "-c",
            "cassandra-operator",
            "-m",
            "test",
        ],
        category="build",
        cwd=repository_root(),
        operation="build reproduction controller",
    )


def after_reproducing_cassandra_operator_indirect_1() -> None:
    current_cfg = "controllers/cassandra-operator/config.json"
    bkp_cfg = "controllers/cassandra-operator/config.json.bkp"
    shutil.move(repository_root() / bkp_cfg, repository_root() / current_cfg)
    log.info(
        "building cassandra-operator image with the fix of https://github.com/instaclustr/cassandra-operator/issues/400"
    )
    run_process(
        [
            sys.executable,
            "-m",
            "sieve_tool",
            "build",
            "-c",
            "cassandra-operator",
            "-m",
            "test",
        ],
        category="build",
        cwd=repository_root(),
        operation="build reproduction controller",
    )


reprod_map: dict[str, dict[str, Reproduction]] = {
    "cass-operator": {
        "intermediate-state-1": Reproduction(
            "recreate", "cass-operator-intermediate-state-1.yaml"
        ),
        "intermediate-state-2": Reproduction(
            "recreate", "cass-operator-intermediate-state-2.yaml"
        ),
        "stale-state-1": Reproduction("recreate", "cass-operator-stale-state-1.yaml"),
    },
    "cassandra-operator": {
        "stale-state-1": Reproduction(
            "recreate", "cassandra-operator-stale-state-1.yaml"
        ),
        "stale-state-2": Reproduction(
            "scaledown-scaleup", "cassandra-operator-stale-state-2.yaml"
        ),
        "unobserved-state-1": Reproduction(
            "scaledown-scaleup",
            "cassandra-operator-unobserved-state-1.yaml",
        ),
        "indirect-1": Reproduction(
            "scaledown-scaleup",
            "cassandra-operator-indirect-1.yaml",
            before_reproducing_cassandra_operator_indirect_1,
            after_reproducing_cassandra_operator_indirect_1,
        ),
        "indirect-2": Reproduction(
            "scaledown-scaleup-brittle",
            "cassandra-operator-indirect-2.yaml",
        ),
    },
    "casskop-operator": {
        "intermediate-state-1": Reproduction(
            "scaledown-to-zero",
            "casskop-intermediate-state-1.yaml",
        ),
        "stale-state-1": Reproduction("recreate", "casskop-stale-state-1.yaml"),
        "stale-state-2": Reproduction("reducepdb", "casskop-stale-state-2.yaml"),
        "unobserved-state-1": Reproduction(
            "scaledown-to-zero", "casskop-unobserved-state-1.yaml"
        ),
    },
    "elastic-operator": {
        "stale-state-1": Reproduction(
            "recreate", "elastic-operator-stale-state-1.yaml"
        ),
        "stale-state-2": Reproduction(
            "scaledown-scaleup", "elastic-operator-stale-state-2.yaml"
        ),
    },
    "mongodb-operator": {
        "intermediate-state-1": Reproduction(
            "disable-enable-shard",
            "mongodb-operator-intermediate-state-1.yaml",
        ),
        "intermediate-state-2": Reproduction(
            "run-cert-manager",
            "mongodb-operator-intermediate-state-2.yaml",
        ),
        "stale-state-1": Reproduction(
            "recreate", "mongodb-operator-stale-state-1.yaml"
        ),
        "stale-state-2": Reproduction(
            "disable-enable-shard",
            "mongodb-operator-stale-state-2.yaml",
        ),
        "stale-state-3": Reproduction(
            "disable-enable-arbiter",
            "mongodb-operator-stale-state-3.yaml",
        ),
        "unobserved-state-1": Reproduction(
            "disable-enable-arbiter",
            "mongodb-operator-unobserved-state-1.yaml",
        ),
        "indirect-1": Reproduction(
            "disable-enable-shard", "mongodb-operator-indirect-1.yaml"
        ),
        "indirect-2": Reproduction("recreate", "mongodb-operator-indirect-2.yaml"),
        "indirect-3": Reproduction(
            "disable-enable-shard-brittle",
            "mongodb-operator-indirect-3.yaml",
        ),
    },
    "nifikop-operator": {
        "intermediate-state-1": Reproduction(
            "change-config", "nifikop-intermediate-state-1.yaml"
        ),
        "intermediate-state-2": Reproduction(
            "recreate", "nifikop-intermediate-state-2.yaml"
        ),
        "indirect-1": Reproduction("scaledown-scaleup", "nifikop-indirect-1.yaml"),
    },
    "rabbitmq-operator": {
        "intermediate-state-1": Reproduction(
            "resize-pvc",
            "rabbitmq-operator-intermediate-state-1.yaml",
        ),
        "stale-state-1": Reproduction(
            "recreate", "rabbitmq-operator-stale-state-1.yaml"
        ),
        "stale-state-2": Reproduction(
            "resize-pvc", "rabbitmq-operator-stale-state-2.yaml"
        ),
        "unobserved-state-1": Reproduction(
            "scaleup-scaledown",
            "rabbitmq-operator-unobserved-state-1.yaml",
        ),
    },
    "xtradb-operator": {
        "intermediate-state-1": Reproduction(
            "disable-enable-proxysql",
            "xtradb-operator-intermediate-state-1.yaml",
        ),
        "intermediate-state-2": Reproduction(
            "run-cert-manager",
            "xtradb-operator-intermediate-state-2.yaml",
        ),
        "intermediate-state-3": Reproduction(
            "recreate",
            "xtradb-operator-intermediate-state-3.yaml",
        ),
        "stale-state-1": Reproduction("recreate", "xtradb-operator-stale-state-1.yaml"),
        "stale-state-2": Reproduction(
            "disable-enable-haproxy",
            "xtradb-operator-stale-state-2.yaml",
        ),
        "stale-state-3": Reproduction(
            "disable-enable-proxysql",
            "xtradb-operator-stale-state-3.yaml",
        ),
        "unobserved-state-1": Reproduction(
            "scaleup-scaledown",
            "xtradb-operator-unobserved-state-1.yaml",
        ),
    },
    "yugabyte-operator": {
        "stale-state-1": Reproduction(
            "disable-enable-tls", "yugabyte-operator-stale-state-1.yaml"
        ),
        "stale-state-2": Reproduction(
            "disable-enable-tuiport",
            "yugabyte-operator-stale-state-2.yaml",
        ),
        "unobserved-state-1": Reproduction(
            "scaleup-scaledown-tserver",
            "yugabyte-operator-unobserved-state-1.yaml",
        ),
        "indirect-1": Reproduction(
            "disable-enable-tuiport",
            "yugabyte-operator-indirect-1.yaml",
            before_reproducing_yugabyte_operator_indirect_1,
            after_reproducing_yugabyte_operator_indirect_1,
        ),
        "indirect-2": Reproduction(
            "disable-enable-tls", "yugabyte-operator-indirect-2.yaml"
        ),
    },
    "zookeeper-operator": {
        "stale-state-1": Reproduction(
            "recreate", "zookeeper-operator-stale-state-1.yaml"
        ),
        "stale-state-2": Reproduction(
            "scaledown-scaleup", "zookeeper-operator-stale-state-2.yaml"
        ),
        "unobserved-state-1": Reproduction(
            "scaledown-scaleup",
            "zookeeper-operator-unobserved-state-1.yaml",
        ),
        "indirect-1": Reproduction("recreate", "zookeeper-operator-indirect-1.yaml"),
    },
}


def reproduce_single_bug(
    controller: str,
    bug: str,
    registry: str,
    skip: bool,
    output: Path,
    common_config: CommonConfig,
) -> dict[str, Any]:
    entry = reprod_map[controller][bug]
    before, after = entry.before, entry.after
    root = repository_root()
    plan = root / "fixtures/reproductions" / entry.plan
    if not skip:
        try:
            if before:
                before()
            started = time.time()
            result, context = runner.run(
                str(root / "controllers" / controller),
                entry.workload,
                str(output),
                "test",
                str(plan),
                registry,
                False,
                False,
                oracle_root=str(root / "fixtures/oracles"),
                common_config=common_config,
            )
            runner.save_run_result(context, result, started)
        finally:
            if after:
                after()
    path = output / f"{controller}-{entry.workload}-{plan.name}.json"
    data = json.loads(path.read_text())[controller][entry.workload]["test"]
    content = next(iter(data.values()))
    return {
        "reproduced": bool(
            content["number_errors"]
            and content["injection_completed"]
            and content["no_exception"]
        ),
        "test-result-file": str(path),
    }


def reproduce_bug(
    controller: str,
    bug: str,
    registry: str,
    skip: bool,
    output: Path,
    common_config: CommonConfig,
) -> dict[str, dict[str, Any]]:
    if bug == "all":
        names = [
            name for name in reprod_map[controller] if not name.startswith("indirect")
        ]
    elif bug in ("intermediate-state", "unobserved-state", "stale-state", "indirect"):
        names = [name for name in reprod_map[controller] if name.startswith(bug)]
    else:
        names = [bug]
    return {
        name: reproduce_single_bug(
            controller, name, registry, skip, output, common_config
        )
        for name in names
    }


def run(
    controller: str,
    bug: str,
    registry: str,
    skip: bool,
    output: Path,
    common_config: CommonConfig,
) -> int:
    controllers = list(reprod_map) if controller == "all" else [controller]
    if any(name not in reprod_map for name in controllers):
        raise ValueError(f"No historical reproductions for {controller}")
    results = {
        name: reproduce_bug(name, bug, registry, skip, output, common_config)
        for name in controllers
    }
    rows = ["controller\tbug\treproduced\ttest-result-file"]
    for name, cases in results.items():
        for identifier, result in cases.items():
            rows.append(
                f"{name}\t{identifier}\t{result['reproduced']}\t{result['test-result-file']}"
            )
    path = output / "reproduction-stats.tsv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(rows) + "\n")
    print(path.read_text())  # noqa: T201  # the command's result table
    return (
        0
        if all(
            result["reproduced"]
            for cases in results.values()
            for result in cases.values()
        )
        else 1
    )
