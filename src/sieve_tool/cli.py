"""The installed Sieve command-line interface."""

import argparse
import json
import logging
import re
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from sieve_tool.paths import cache_path, find_repository, repository
from sieve_tool.process import Cancelled, ProcessError, cancellation_signals, execution

if TYPE_CHECKING:
    # Annotations are evaluated lazily, so these names are not needed at runtime.
    from sieve_tool.config import CommonConfig
    from sieve_tool.context import TestContext
    from sieve_tool.oracle.results import TestResult

    Commands = argparse._SubParsersAction[argparse.ArgumentParser]


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(
        prog="sieve", description="Reliability testing for Kubernetes controllers"
    )
    command.add_argument(
        "--repo", type=Path, help="Sieve checkout containing controllers and Go sources"
    )
    command.add_argument(
        "--config", type=Path, help="JSON overrides for the packaged harness defaults"
    )
    commands = command.add_subparsers(dest="command", required=True)
    for add in (
        _add_build,
        _add_runs,
        _add_reproduce,
        _add_report,
        _add_metadata,
        _add_doctor,
        _add_check_plans,
        _add_controller,
        _add_acceptance,
        _add_ci,
    ):
        add(commands)
    return command


def _add_build(commands: Commands) -> None:
    build = commands.add_parser("build", help="Build node or controller images")
    build.add_argument(
        "-c", "--controller", help="Controller name; omit to build Kubernetes nodes"
    )
    build.add_argument(
        "-m", "--mode", choices=("learn", "test", "vanilla", "all"), required=True
    )
    build.add_argument(
        "--kubernetes-version",
        help="Node image version to build; use the version in the controller's config.json",
    )
    build.add_argument(
        "--revision", help="Override the controller's pinned Git revision"
    )
    build.add_argument("--build-only", action="store_true")
    build.add_argument("--push", action="store_true")
    build.add_argument("-r", "--registry")


def _add_runs(commands: Commands) -> None:
    for mode in ("learn", "test", "vanilla"):
        run = commands.add_parser(mode, help=f"Run a {mode} workload")
        run.add_argument("-c", "--controller", required=True)
        run.add_argument("-w", "--workload", required=mode != "test")
        run.add_argument(
            "-o",
            "--output",
            type=Path,
            help=f"Result root; default runs/{mode}/<unique-run-id>",
        )
        run.add_argument("-r", "--registry")
        run.add_argument(
            "--oracle-root",
            type=Path,
            help="Reference root containing controller/workload directories; default runs/oracles",
        )
        run.add_argument("--postprocess", action="store_true")
        if mode == "learn":
            run.add_argument(
                "--build-oracle", action=argparse.BooleanOptionalAction, default=True
            )
        elif mode == "test":
            run.add_argument("-p", "--plan", type=Path, required=True)
            run.add_argument(
                "--batch",
                action="store_true",
                help="Execute all YAML plans in the given directory",
            )


def _add_reproduce(commands: Commands) -> None:
    reproduce = commands.add_parser(
        "reproduce", help="Run historical bug reproductions"
    )
    reproduce.add_argument("-c", "--controller", required=True)
    reproduce.add_argument("-b", "--bug", default="all")
    reproduce.add_argument("-r", "--registry")
    reproduce.add_argument(
        "-o", "--output", type=Path, help="Result root; required with --skip"
    )
    reproduce.add_argument("--skip", action="store_true", help="Read existing results")


def _add_report(commands: Commands) -> None:
    report = commands.add_parser(
        "report", help="Report potential bugs from saved results"
    )
    report.add_argument("--results", type=Path)
    report.add_argument(
        "--plans",
        type=Path,
        help="Count a generated plan corpus without implying it was all executed",
    )
    report_kind = report.add_mutually_exclusive_group()
    report_kind.add_argument(
        "--proofs",
        action="store_true",
        help="Report physical and semantic evidence separately from raw alarms",
    )
    report_kind.add_argument(
        "--write-denial",
        action="store_true",
        help="Summarize write-denial verdicts (default results: runs/vanilla)",
    )
    report.add_argument(
        "--json", action="store_true", help="Print --write-denial verdicts as JSON"
    )


def _add_metadata(commands: Commands) -> None:
    metadata = commands.add_parser(
        "metadata", help="Plan and review bounded metadata history cases"
    )
    metadata_ops = metadata.add_subparsers(dest="operation", required=True)
    metadata_plan = metadata_ops.add_parser(
        "plan", help="Freeze control and fault plans; launches no workloads"
    )
    metadata_plan.add_argument(
        "-c", "--controller", action="append", dest="controllers"
    )
    metadata_plan.add_argument("--max-cases", type=int, default=16)
    metadata_plan.add_argument("-o", "--output", type=Path, required=True)
    metadata_report = metadata_ops.add_parser(
        "report", help="Pair executed cases with a frozen exploration"
    )
    metadata_report.add_argument("--exploration", type=Path, required=True)
    metadata_report.add_argument("--case", type=Path, action="append", default=[])
    metadata_report.add_argument("-o", "--output", type=Path, required=True)
    metadata_summary = metadata_ops.add_parser(
        "summary", help="Summarize declared histories and executed cases"
    )
    metadata_summary.add_argument("--case", type=Path, action="append", required=True)
    metadata_summary.add_argument("-o", "--output", type=Path, required=True)
    metadata_coverage = metadata_ops.add_parser(
        "coverage", help="Check a collected trace for delivery overlap"
    )
    metadata_coverage.add_argument("trace", type=Path)
    metadata_coverage.add_argument("--observations", type=Path, required=True)
    metadata_coverage.add_argument("-o", "--output", type=Path, required=True)


def _add_doctor(commands: Commands) -> None:
    commands.add_parser("doctor", help="Check external tools and Python dependencies")


def _add_check_plans(commands: Commands) -> None:
    plan_check = commands.add_parser(
        "check-plans", help="Compare learned plans with historical reproductions"
    )
    plan_check.add_argument("--plans", type=Path)
    plan_check.add_argument("--trace", type=Path)


def _add_controller(commands: Commands) -> None:
    controller = commands.add_parser(
        "controller", help="Manage controller integrations"
    )
    operations = controller.add_subparsers(dest="operation", required=True)
    initialize = operations.add_parser("init", help="Create a controller integration")
    initialize.add_argument("name")


def _add_acceptance(commands: Commands) -> None:
    acceptance = commands.add_parser(
        "acceptance", help="Run or verify the maintained acceptance suite"
    )
    acceptance_ops = acceptance.add_subparsers(dest="operation", required=True)
    image_build = acceptance_ops.add_parser("build-images")
    image_build.add_argument("--fixture", default="secret-generator")
    image_build.add_argument("--expected-revision", required=True)
    image_build.add_argument("--registry", required=True)
    image_build.add_argument("--output", type=Path, required=True)
    acceptance_run = acceptance_ops.add_parser("run")
    acceptance_run.add_argument("--fixture", default="secret-generator")
    acceptance_run.add_argument("--expected-revision", required=True)
    acceptance_run.add_argument("--images", type=Path, required=True)
    acceptance_run.add_argument("--suite", choices=("smoke", "full"), default="smoke")
    acceptance_run.add_argument("--output", type=Path, required=True)
    acceptance_verify = acceptance_ops.add_parser("verify")
    acceptance_verify.add_argument("--fixture", default="secret-generator")
    acceptance_verify.add_argument("--results", type=Path, required=True)
    acceptance_verify.add_argument("--output", type=Path)


def _add_ci(commands: Commands) -> None:
    ci = commands.add_parser("ci", help="Manage generated workflows")
    ci_operations = ci.add_subparsers(dest="operation", required=True)
    ci_operations.add_parser("generate", help="Regenerate build/reproduction workflows")
    verify = ci_operations.add_parser(
        "verify-revision", help="Verify a clean checkout at an immutable commit"
    )
    verify.add_argument("--checkout", type=Path)
    verify.add_argument("--expected", required=True)
    verify.add_argument("--output", type=Path)
    install = ci_operations.add_parser(
        "install-integration",
        help="Install tracked assets from a verified integration commit",
    )
    install.add_argument("--checkout", type=Path, required=True)
    install.add_argument("--expected", required=True)
    install.add_argument("--subdirectory", required=True)
    install.add_argument("--controller", required=True)


def _controller(root: Path, name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise ValueError("Controller must be a name under controllers/, not a path")
    directory = root / "controllers" / name
    if not (directory / "config.json").is_file():
        raise ValueError(f"Controller {name!r} not found under {root / 'controllers'}")
    return str(directory)


def _input(path: Path | None, root: Path) -> Path | None:
    if path is None:
        return None
    path = path.expanduser()
    if not path.is_absolute() and not path.exists():
        path = root / path
    return path.resolve()


def successful(result: TestResult | None, context: TestContext) -> bool:
    if result is None:
        path = Path(context.result_dir) / "workload.log"
        return path.is_file() and path.read_text().strip() == "FINISH-SIEVE-TEST"
    return (
        result.no_exception
        and result.injection_completed
        and result.workload_completed
        and not (
            result.common_errors or result.end_state_errors or result.history_errors
        )
    )


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    try:
        with cancellation_signals():
            return _main(argv)
    except Cancelled as error:
        print(f"sieve: {error}", file=sys.stderr)
        return 128 + error.signum
    except KeyboardInterrupt:
        print("sieve: interrupted", file=sys.stderr)
        return 130


def _main(argv: Sequence[str] | None = None) -> int:
    arguments = parser().parse_args(argv)
    try:
        if arguments.command == "doctor":
            from sieve_tool.doctor import run

            return run()
        root = find_repository(arguments.repo)
        # Resolve user paths before entering the repository's execution scope.
        for name in (
            "config",
            "plan",
            "oracle_root",
            "results",
            "images",
            "checkout",
            "exploration",
            "trace",
            "observations",
        ):
            if hasattr(arguments, name):
                setattr(arguments, name, _input(getattr(arguments, name), root))
        if hasattr(arguments, "case"):
            arguments.case = [_input(path, root) for path in arguments.case]
        if getattr(arguments, "output", None) is not None:
            arguments.output = arguments.output.expanduser().resolve()
        with repository(root):
            from sieve_tool.config import get_common_config

            common = get_common_config(arguments.config)
            with execution(
                common.process_timeouts, cache_path("commands", uuid4().hex)
            ):
                return _dispatch(arguments, root, common)
    except (ValueError, OSError) as error:
        print(f"sieve: {error}", file=sys.stderr)
        return 1
    except ProcessError as error:
        print(f"sieve: {error}", file=sys.stderr)
        return 1


def _write_new_json(path: Path, value: object) -> None:
    if path.exists() or path.is_symlink():
        raise ValueError(f"{path} already exists; choose a fresh output")
    with path.open("x") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")


def _run_identifier() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]


def _build(arguments: argparse.Namespace, root: Path, common: CommonConfig) -> int:
    registry = arguments.registry or common.container_registry
    if not arguments.controller:
        from sieve_tool.build.kubernetes import build_nodes

        if not arguments.kubernetes_version:
            raise ValueError(
                "--kubernetes-version is required to build nodes; "
                "use the kubernetes_version in the controller's config.json"
            )
        build_nodes(
            arguments.kubernetes_version, arguments.mode, registry, arguments.push
        )
        return 0
    from sieve_tool.build.controllers import build_controllers
    from sieve_tool.config import load_controller_config

    directory = _controller(root, arguments.controller)
    config = load_controller_config(directory)
    if arguments.revision:
        config.commit = arguments.revision
    if arguments.mode == "all" and arguments.build_only:
        raise ValueError("--build-only requires a single build mode")
    build_controllers(
        directory,
        config,
        arguments.mode,
        arguments.build_only,
        arguments.push,
        registry,
    )
    return 0


def _run(arguments: argparse.Namespace, root: Path, common: CommonConfig) -> int:
    from sieve_tool.runtime import runner

    mode = arguments.command
    directory = _controller(root, arguments.controller)
    output = str(arguments.output or root / "runs" / mode / _run_identifier())
    build_oracle = getattr(arguments, "build_oracle", False)
    if arguments.postprocess and build_oracle:
        raise ValueError("--postprocess requires --no-build-oracle")
    plan = str(arguments.plan) if mode == "test" else f"{mode}.yaml"
    run_arguments = (
        directory,
        arguments.workload,
        output,
        mode,
        plan,
        arguments.registry or common.container_registry,
        arguments.postprocess,
        build_oracle,
    )
    oracle_root = str(arguments.oracle_root or root / "runs/oracles")
    if getattr(arguments, "batch", False):
        results = runner.run_batch(
            *run_arguments, oracle_root=oracle_root, common_config=common
        )
        passed = bool(results) and all(
            successful(result, context) for result, context in results
        )
        return 0 if passed else 1
    started = time.time()
    result, context = runner.run(
        *run_arguments, oracle_root=oracle_root, common_config=common
    )
    runner.save_run_result(context, result, started)
    return 0 if successful(result, context) else 1


def _reproduce(arguments: argparse.Namespace, root: Path, common: CommonConfig) -> int:
    from sieve_tool.reproduce import run

    if arguments.skip and arguments.output is None:
        raise ValueError(
            "--skip requires --output pointing to a previous reproduction run"
        )
    return run(
        arguments.controller,
        arguments.bug,
        arguments.registry or common.container_registry,
        arguments.skip,
        arguments.output or root / "runs/test" / _run_identifier(),
        common,
    )


def _report(arguments: argparse.Namespace, root: Path, common: CommonConfig) -> int:
    from sieve_tool.reporting.report import proof_report, report

    if arguments.plans is not None and not arguments.proofs:
        raise ValueError("--plans requires --proofs")
    if arguments.json and not arguments.write_denial:
        raise ValueError("--json requires --write-denial")
    if arguments.write_denial:
        from sieve_tool.workloads.write_catalog import print_report

        return print_report(arguments.results or root / "runs/vanilla", arguments.json)
    results_dir = arguments.results or root / "runs/test"
    if arguments.proofs:
        return proof_report(results_dir, arguments.plans)
    return report(results_dir)


def _metadata(arguments: argparse.Namespace, root: Path, common: CommonConfig) -> int:
    if arguments.operation == "plan":
        from sieve_tool.workloads.metadata.explorer import freeze

        controllers = arguments.controllers
        freeze(
            arguments.output,
            tuple(controllers) if controllers else None,
            arguments.max_cases,
        )
        return 0
    if arguments.operation == "report":
        from sieve_tool.workloads.metadata.explorer import report

        try:
            result = report(arguments.exploration, arguments.case)
        except (KeyError, TypeError) as error:
            raise ValueError(f"invalid exploration: {error}") from error
        _write_new_json(arguments.output, result)
        return 0
    if arguments.operation == "summary":
        from sieve_tool.workloads.metadata.summary import summarize

        _write_new_json(arguments.output, summarize(arguments.case))
        return 0
    from sieve_tool.workloads.metadata.coverage import review

    coverage = review(arguments.trace, arguments.observations)
    _write_new_json(arguments.output, coverage)
    return 0 if coverage["verified"] else 1


def _controller_command(
    arguments: argparse.Namespace, root: Path, common: CommonConfig
) -> int:
    from sieve_tool.scaffold import create

    print(create(root / "controllers", arguments.name))
    return 0


def _acceptance(arguments: argparse.Namespace, root: Path, common: CommonConfig) -> int:
    from sieve_tool.acceptance import runner as acceptance_runner
    from sieve_tool.acceptance.evidence import verify
    from sieve_tool.acceptance.suite import load_suite

    if arguments.operation == "build-images":
        acceptance_runner.build_images(
            root,
            arguments.expected_revision,
            arguments.registry,
            arguments.output,
            common,
            arguments.fixture,
        )
        return 0
    if arguments.operation == "run":
        summary = acceptance_runner.execute(
            root,
            arguments.expected_revision,
            arguments.images,
            arguments.suite,
            arguments.output,
            common,
            arguments.fixture,
        )
    else:
        summary = verify(arguments.results, load_suite(root, arguments.fixture))
        if arguments.output is not None:
            with arguments.output.open("x") as stream:
                json.dump(summary, stream, indent=2)
    print(json.dumps({k: v for k, v in summary.items() if k != "tests"}))
    return 0


def _ci(arguments: argparse.Namespace, root: Path, common: CommonConfig) -> int:
    if arguments.operation == "generate":
        from sieve_tool.devtools.ci import generate_workflows

        generate_workflows(root / ".github/workflows")
        return 0
    if arguments.operation == "install-integration":
        from sieve_tool.devtools.revisions import install_integration

        install_integration(
            root,
            arguments.checkout,
            arguments.expected,
            arguments.subdirectory,
            arguments.controller,
        )
        return 0
    from sieve_tool.devtools.revisions import verify_revision

    source = verify_revision(arguments.checkout or root, arguments.expected)
    if arguments.output is not None:
        arguments.output.parent.mkdir(parents=True, exist_ok=True)
        with arguments.output.open("x") as stream:
            json.dump(source, stream, indent=2)
    print(source["revision"])
    return 0


def _check_plans(
    arguments: argparse.Namespace, root: Path, common: CommonConfig
) -> int:
    if arguments.plans is None and arguments.trace is None:
        from sieve_tool.reporting.plan_check import check

        return check(root)
    from sieve_tool.reporting.plan_check import diagnose

    if arguments.plans is None or arguments.trace is None:
        raise ValueError("--plans and --trace must be supplied together")
    return diagnose(arguments.plans, arguments.trace)


Handler = Callable[[argparse.Namespace, Path, "CommonConfig"], int]

_HANDLERS: dict[str, Handler] = {
    "build": _build,
    "learn": _run,
    "test": _run,
    "vanilla": _run,
    "reproduce": _reproduce,
    "report": _report,
    "metadata": _metadata,
    "controller": _controller_command,
    "acceptance": _acceptance,
    "ci": _ci,
    "check-plans": _check_plans,
}


def _dispatch(arguments: argparse.Namespace, root: Path, common: CommonConfig) -> int:
    handler = _HANDLERS.get(arguments.command)
    if handler is None:
        raise ValueError(f"Unsupported command: {arguments.command}")
    return handler(arguments, root, common)
