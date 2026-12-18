"""Human-readable alarm reporting; no comparison decisions are made here."""

import logging
from typing import Any

from sieve_tool.console import Color, cprint
from sieve_tool.context import TestContext
from sieve_tool.events import Object
from sieve_tool.oracle.results import TestResult
from sieve_tool.plans import load_plan

log = logging.getLogger(__name__)

_PAUSE_POINTS = {
    "beforeControllerRead": "before the controller reads ",
    "afterControllerRead": "after the controller reads ",
    "beforeControllerWrite": "before the controller writes ",
    "afterControllerWrite": "after the controller writes ",
}
_ANNOTATED_CALL_TIMING = {
    "beforeAnnotatedAPICall": "before",
    "afterAnnotatedAPICall": "after",
}
_OBSERVATION_POINTS = {
    "beforeAPIServerRecv": "before the API server {by} receives the event:\n",
    "afterAPIServerRecv": "after the API server {by} receives the event:\n",
    "beforeControllerRecv": "before the controller {controller} receives the event:\n",
    "afterControllerRecv": "after the controller {controller} receives the event:\n",
    "beforeControllerWrite": "before the controller {controller} issues:\n",
    "afterControllerWrite": "after the controller {controller} issues:\n",
}
_OBJECT_CHANGES = {
    "onObjectCreate": "create",
    "onObjectDelete": "delete",
    "onObjectUpdate": "update",
}


def convert_occurrence(occurrence: str) -> str:
    if occurrence[-2:] in {"11", "12", "13"}:
        return occurrence + "th"
    suffixes = {"1": "st", "2": "nd", "3": "rd"}
    return occurrence + suffixes.get(occurrence[-1:], "th")


def generate_perturbation_description(test_context: TestContext) -> str:
    test_plan_content: Object = load_plan(test_context.test_plan).to_dict()
    if test_plan_content["actions"] is None:
        return "Sieve does not perform any actions."
    return "".join(
        _describe_action(action, test_context)
        for action in test_plan_content["actions"]
    )


def _describe_action(action: dict[str, Any], test_context: TestContext) -> str:
    controller = test_context.controller_config.controller_pod_label
    description = "Sieve " + _describe_step(action, test_context)
    description += " when the trigger expression {} is satisfied, where\n".format(
        action["trigger"]["expression"]
    )
    for trigger in action["trigger"]["definitions"]:
        description += _describe_trigger(trigger, controller)
    return description


def _describe_step(action: dict[str, Any], test_context: TestContext) -> str:
    controller = test_context.controller_config.controller_pod_label
    match action["actionType"]:
        case "pauseAPIServer":
            return "pauses the API server {}".format(action["apiServerName"])
        case "resumeAPIServer":
            return "resumes the API server {}".format(action["apiServerName"])
        case "pauseController":
            scope = action.get("pauseScope", "all")
            return "pauses the controller {} {}{}".format(
                controller,
                _PAUSE_POINTS[action["pauseAt"]],
                "any object" if scope == "all" else scope,
            )
        case "resumeController":
            return f"resumes the controller {controller}"
        case "restartController":
            return f"restarts the controller {controller}"
        case "reconnectController":
            return (
                "reconnects the controller {} from API server {} to API server {}"
            ).format(
                controller,
                test_context.common_config.leading_api,
                action["reconnectAPIServer"],
            )
    raise AssertionError(f"unknown action type {action['actionType']}")


def _describe_trigger(trigger: dict[str, Any], controller: str) -> str:
    condition = trigger["condition"]
    description = "{} is satisfied ".format(trigger["triggerName"])
    if condition["conditionType"] == "onTimeout":
        return description + "by a {}-second timeout.\n".format(
            condition["timeoutValue"]
        )
    if condition["conditionType"] == "onAnnotatedAPICall":
        timing = _ANNOTATED_CALL_TIMING[trigger["observationPoint"]["when"]]
        description += "{} the annotated API {}.{} (in {} from module {})".format(
            timing,
            condition["receiverType"],
            condition["funName"],
            condition["filePath"],
            condition["module"],
        )
        return description + " is called with the {} occurrence.\n".format(
            convert_occurrence(str(condition["occurrence"]))
        )
    return description + _describe_object_event(trigger, controller)


def _describe_object_event(trigger: dict[str, Any], controller: str) -> str:
    condition = trigger["condition"]
    point = trigger["observationPoint"]
    resource_key = condition["resourceKey"]
    description = _OBSERVATION_POINTS.get(point["when"], "").format(
        by=point.get("by"), controller=controller
    )
    if condition["conditionType"] in _OBJECT_CHANGES:
        verb = _OBJECT_CHANGES[condition["conditionType"]]
        description += f"{verb} {resource_key} "
        if verb == "update" and "prevStateDiff" in condition:
            description += "from\n{}\nto\n{}\n".format(
                condition["prevStateDiff"], condition["curStateDiff"]
            )
    elif condition["conditionType"] == "onAnyFieldModification":
        description += "update {} so that any field in\n{}\nis modified ".format(
            resource_key, condition["prevStateDiff"]
        )
    return description + "with the {} occurrence.\n".format(
        convert_occurrence(str(condition["occurrence"]))
    )


def print_error_and_debugging_info(
    test_context: TestContext, test_result: TestResult
) -> None:
    if not test_result.injection_completed:
        cprint("injection is not completed", Color.WARNING)

    if not test_result.workload_completed:
        cprint("workload is not completed", Color.WARNING)

    if len(test_result.common_errors) > 0:
        cprint(
            f"{len(test_result.common_errors)} detected errors as follows",
            Color.FAIL,
        )
        cprint("\n".join(test_result.common_errors) + "\n", Color.FAIL)

    if len(test_result.end_state_errors) > 0:
        cprint(
            f"{len(test_result.end_state_errors)} detected end state inconsistencies as follows",
            Color.FAIL,
        )
        cprint("\n".join(test_result.end_state_errors) + "\n", Color.FAIL)

    if len(test_result.history_errors) > 0:
        cprint(
            f"{len(test_result.history_errors)} detected history inconsistencies as follows",
            Color.FAIL,
        )
        cprint("\n".join(test_result.history_errors) + "\n", Color.FAIL)

    if test_context.common_config.generate_debugging_information_enabled:
        desc = "[PERTURBATION DESCRIPTION]\n" + generate_perturbation_description(
            test_context
        )
        log.info(desc)
