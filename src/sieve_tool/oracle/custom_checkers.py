"""Extra safety properties checked against every learned state.

Add a ``SafetyCheckerSuite`` to ``customized_safety_checker_suites`` to check
a property of your own. Sieve reports an alarm for any state where the checker
returns False. For example, to require that a StatefulSet never has more than
one replica::

    def single_replica(state: CustomState) -> bool:
        value = state.get("statefulset/default/rabbitmq-cluster-server")
        return value is None or json.loads(value)["Spec"]["Replicas"] <= 1

    customized_safety_checker_suites = [
        SafetyCheckerSuite(
            ["statefulset/default/rabbitmq-cluster-server"],
            "single_replica",
            single_replica,
        )
    ]
"""

from dataclasses import dataclass

from sieve_tool.oracle.safety_checker import SafetyChecker


@dataclass(frozen=True)
class SafetyCheckerSuite:
    resource_keys: list[str]
    checker_name: str
    checker_function: SafetyChecker


customized_safety_checker_suites: list[SafetyCheckerSuite] = []
