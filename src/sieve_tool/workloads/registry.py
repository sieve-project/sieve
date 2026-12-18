"""Route a profile's workload name to the code that runs it.

A profile's ``workloads/workload.py`` passes its routes to ``dispatch``. Keys
are exact workload names, or prefixes ending in ``*``. Each handler receives
the full argument list, starting with the workload name; anything else goes to
the default handler. Handlers named as ``"module:function"`` are imported only
when selected, from the profile's workloads directory.
"""

import importlib
import sys
from collections.abc import Callable, Mapping, Sequence

type Handler = Callable[[list[str]], int]


def lazy(target: str) -> Handler:
    """A handler that imports ``module:function`` when it runs."""
    module, _, name = target.partition(":")

    def run(argv: list[str]) -> int:
        return int(getattr(importlib.import_module(module), name)(argv))

    return run


def write_denial(argv: list[str]) -> int:
    """Run a write-denial case with the profile's ``denial_target.ADAPTER``."""
    from sieve_tool.workloads.write_denial import main

    return main(argv, importlib.import_module("denial_target").ADAPTER)


WRITE_DENIAL = {"write-denial-*": write_denial}


def select(routes: Mapping[str, Handler], name: str) -> Handler | None:
    for key, handler in routes.items():
        if name == key or (key.endswith("*") and name.startswith(key[:-1])):
            return handler
    return None


def dispatch(
    routes: Mapping[str, Handler],
    default: Handler,
    argv: Sequence[str] | None = None,
) -> int:
    """Run the handler for the workload named by the first argument."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    handler = select(routes, arguments[0] if arguments else "")
    return (handler or default)(arguments)
