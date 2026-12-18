"""Generate the GitHub Actions workflows that build and reproduce controllers."""

from pathlib import Path
from typing import Any

import yaml

from sieve_tool.constants import RunMode
from sieve_tool.reproduce import reprod_map

# GitHub Actions YAML, built as plain dictionaries.
type Workflow = dict[str, Any]

operators_for_CI: dict[str, list[str]] = {
    "cassandra-operator": ["recreate", "scaledown-scaleup"],
    "casskop-operator": ["recreate", "scaledown-to-zero", "reducepdb"],
    "mongodb-operator": [
        "recreate",
        "scaleup-scaledown",
        "disable-enable-shard",
        "disable-enable-arbiter",
        "run-cert-manager",
    ],
    "nifikop-operator": ["recreate", "scaledown-scaleup", "change-config"],
    "rabbitmq-operator": ["recreate", "scaleup-scaledown", "resize-pvc"],
    "xtradb-operator": [
        "recreate",
        "disable-enable-haproxy",
        "disable-enable-proxysql",
        "run-cert-manager",
        "scaleup-scaledown",
    ],
    "yugabyte-operator": [
        "recreate",
        "scaleup-scaledown-tserver",
        "disable-enable-tls",
        "disable-enable-tuiport",
    ],
    "zookeeper-operator": ["recreate", "scaledown-scaleup"],
}


# Operators whose instrumented images are compiled on every pull request that
# can change a build. They span the client-go versions Sieve instruments.
BUILD_CHECK_OPERATORS = (
    "cassandra-operator",  # client-go from 2019, before Go modules
    "zookeeper-operator",  # v0.17
    "rabbitmq-operator",  # v0.20
    "cert-manager",  # v0.36
    "keda",  # v0.36
    "external-secrets",  # v0.37
    "prometheus-operator",  # v0.37
)

# Only these paths can change how an operator is instrumented or built.
BUILD_PATHS = [
    "go/**",
    "go.work",
    "go.work.sum",
    "src/sieve_tool/build/**",
    "src/sieve_tool/config.py",
    "src/sieve_tool/constants.py",
    "src/sieve_tool/paths.py",
    "src/sieve_tool/process.py",
    "src/sieve_tool/resources/**",
    "src/sieve_tool/devtools/ci.py",
    "controllers/*/build/**",
    "controllers/*/config.json",
    "pyproject.toml",
    "uv.lock",
    ".github/workflows/instrumented-builds.yml",
]


def job_template(self_hosted: bool, *, cluster: bool = True) -> Workflow:
    """Checkout and toolchain setup; ``cluster`` adds what runs need beyond builds."""
    steps: list[Workflow] = [
        {
            "uses": "actions/checkout@v6",
            "with": {
                "ref": "${{ github.event.pull_request.head.sha || github.sha }}",
                "persist-credentials": False,
            },
        },
        {
            "name": "Setup Go environment",
            "uses": "actions/setup-go@v6",
            "with": {
                "go-version-file": "go.work",
                "cache-dependency-path": "**/go.sum",
            },
        },
        {
            "name": "Install uv",
            "uses": "astral-sh/setup-uv@07a047e608db84b3d8c06cd9a7c7dcc9c355c18e",  # v10.3.2
            "with": {"enable-cache": True, "cache-dependency-glob": "uv.lock"},
        },
    ]
    if cluster:
        steps.append(
            {
                "name": "Setup GitHub Package Registry",
                "run": 'echo "${{ secrets.GITHUB_TOKEN }}" | docker login ghcr.io -u "${{ github.actor }}" --password-stdin',
            }
        )
    steps += [
        {
            "name": "Install locked Python environment",
            "run": "uv sync --locked --no-dev",
        },
        {
            "name": "Verify tested revision",
            "run": 'uv run --locked --no-dev sieve ci verify-revision --expected "$EXPECTED_REVISION"',
        },
    ]
    if cluster:
        steps += [
            {
                "name": "Install Kind",
                "run": 'GO111MODULE="on" go install sigs.k8s.io/kind@v0.33.0\nkind',
            },
            {
                "name": "Install Helm",
                "run": "wget https://get.helm.sh/helm-v4.3.1-linux-amd64.tar.gz\ntar -zxvf helm-v4.3.1-linux-amd64.tar.gz\nsudo mv linux-amd64/helm /usr/local/bin/helm\nhelm",
            },
            {
                "name": "Sieve CI config generate",
                "run": "mkdir -p configs\n"
                + "printf '%s\\n' '{\"workload_conditional_wait_timeout\": 1000}' > configs/local.json",
            },
        ]
    return {
        "runs-on": "self-hosted" if self_hosted else "ubuntu-22.04",
        "env": {
            "GOPATH": "/home/runner/go",
            "KUBECONFIG": "/home/runner/.kube/config",
            "EXPECTED_REVISION": "${{ github.event.pull_request.head.sha || github.sha }}",
        },
        "steps": steps,
    }


def collect_log_step(operator: str) -> Workflow:
    return {
        "uses": "actions/upload-artifact@v4",
        "if": "always()",
        "with": {"name": f"sieve-{operator}-log", "path": "runs"},
    }


def persistent_data_step(operator: str) -> Workflow:
    return {
        "uses": "JamesIves/github-pages-deploy-action@4.1.5",
        "name": "Persistent oracle data",
        "with": {
            "branch": "oracle-data",
            "folder": f"runs/oracles/{operator}",
            "target-folder": f"{operator}/oracle",
        },
    }


def generate_controller_image_build_jobs(self_hosted: bool) -> dict[str, Workflow]:
    jobs = {}
    for operator in operators_for_CI:
        job = job_template(self_hosted)
        build_modes = [
            RunMode.LEARN,
            RunMode.TEST,
            RunMode.VANILLA,
        ]
        build_image = [
            {
                "name": f"Build Image - {mode}",
                "run": f"uv run --locked --no-dev sieve build -c {operator} -m {mode} --push -r $IMAGE_NAMESPACE ",
            }
            for mode in build_modes
        ]
        job["steps"].extend(build_image)
        jobs[operator] = job
    return jobs


def generate_oracle_build_jobs(self_hosted: bool) -> dict[str, Workflow]:
    jobs = {}
    for operator in operators_for_CI:
        job = job_template(self_hosted)
        workload_set = set(operators_for_CI[operator])
        sieve_learn = [
            {
                "name": f"Sieve Learn - {operator} {workload}",
                "run": f"uv run --locked --no-dev sieve learn -c {operator} -w {workload} --build-oracle -r $IMAGE_NAMESPACE",
            }
            for workload in sorted(workload_set)
        ]
        job["steps"].extend(sieve_learn)
        job["steps"].append(collect_log_step(operator))
        job["steps"].append(persistent_data_step(operator))
        jobs[operator] = job
    return jobs


def generate_bug_reproduction_jobs(self_hosted: bool) -> dict[str, Workflow]:
    jobs = {}
    for operator in operators_for_CI:
        job = job_template(self_hosted)
        sieve_test = []
        for bug in sorted(reprod_map[operator].keys()):
            if "indirect" in bug:
                continue
            sieve_test.append(
                {
                    "name": f"Sieve Test - {operator} {bug}",
                    "run": f"uv run --locked --no-dev sieve reproduce -c {operator} -b {bug} -r $IMAGE_NAMESPACE",
                }
            )
        job["steps"].extend(sieve_test)
        job["steps"].append(collect_log_step(operator))
        jobs[operator] = job
    return jobs


def generate_build_check_jobs() -> dict[str, Workflow]:
    """Compile learn and test images; nothing is pushed or run."""
    jobs = {}
    for operator in BUILD_CHECK_OPERATORS:
        job = job_template(False, cluster=False)
        job["steps"].extend(
            {
                "name": f"Build Image - {mode}",
                "run": f"uv run --locked --no-dev sieve build -c {operator} -m {mode} -r $IMAGE_NAMESPACE",
            }
            for mode in (RunMode.LEARN, RunMode.TEST)
        )
        job["steps"].append(
            {
                "uses": "actions/upload-artifact@v4",
                "if": "failure()",
                "with": {
                    "name": f"build-logs-{operator}",
                    "path": ".cache/commands",
                    "if-no-files-found": "ignore",
                    "include-hidden-files": True,
                },
            }
        )
        jobs[operator] = job
    return jobs


# Where the workflows push and pull images; the same as the packaged
# container_registry default.
IMAGE_NAMESPACE = "ghcr.io/sieve-project/action"


def workflow_definitions() -> dict[str, Workflow]:
    return {
        "instrumented-builds.yml": {
            "name": "Instrumented builds",
            "on": {
                "pull_request": {"paths": BUILD_PATHS},
                "workflow_dispatch": None,
            },
            "permissions": {"contents": "read"},
            "env": {"IMAGE_NAMESPACE": IMAGE_NAMESPACE},
            "jobs": generate_build_check_jobs(),
        },
        "example-controller-image-build.yml": {
            "name": "Controller Image Build",
            "on": {"workflow_dispatch": None},
            "permissions": {"contents": "read", "packages": "write"},
            "env": {"IMAGE_NAMESPACE": IMAGE_NAMESPACE},
            "jobs": generate_controller_image_build_jobs(False),
        },
        "oracle-generation.yml": {
            "name": "Oracle Generation",
            "on": {"workflow_dispatch": None},
            "env": {"IMAGE_NAMESPACE": IMAGE_NAMESPACE},
            "jobs": generate_oracle_build_jobs(True),
        },
        "bug-reproduction.yml": {
            "name": "Bug Reproduction",
            "on": {"workflow_dispatch": None},
            "env": {"IMAGE_NAMESPACE": IMAGE_NAMESPACE},
            "jobs": generate_bug_reproduction_jobs(True),
        },
    }


def generate_workflows(directory: str | Path) -> None:
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    for name, data in workflow_definitions().items():
        (target / name).write_text(
            "# Generated by `uv run sieve ci generate`.\n"
            + yaml.safe_dump(data, sort_keys=False, width=1000)
        )
