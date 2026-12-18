import json
import logging
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol, Self

import kubernetes
from kubernetes.client.exceptions import ApiException
from urllib3.exceptions import HTTPError

from sieve_tool.config import get_common_config
from sieve_tool.constants import (
    BOUND,
    EXIST,
    NO_ERROR_MESSAGE,
    POD,
    PVC,
    RUNNING,
    SECRET,
    SERVICE,
    STS,
    TERMINATED,
)
from sieve_tool.kubernetes import api as kubernetes_api
from sieve_tool.kubernetes import load_config
from sieve_tool.paths import repository_root
from sieve_tool.process import (
    ProcessError,
    ProcessTimeout,
    deadline,
    execution,
    request_timeout,
    validate_timeouts,
)
from sieve_tool.process import (
    run as run_process,
)

common_config = get_common_config()
log = logging.getLogger(__name__)

# A failed poll is retried until the wait's own timeout: API errors, transport
# errors and a single request running past its deadline.
POLL_ERRORS = (ApiException, HTTPError, OSError, ProcessTimeout)

type Outcome = tuple[int, str]


class Step(Protocol):
    def run(self) -> Outcome: ...


class Timed(Protocol):
    timeout: float


def bounded_wait[T: Timed](function: Callable[[T], Outcome]) -> Callable[[T], Outcome]:

    def call(self: T) -> Outcome:
        with deadline(self.timeout):
            return function(self)

    return call


def get_pod(resource_name: str, namespace: str) -> Any:
    load_config()
    core_v1 = kubernetes_api(kubernetes.client.CoreV1Api)
    pods = core_v1.list_namespaced_pod(
        namespace=namespace, watch=False, _request_timeout=request_timeout()
    ).items
    target_pod = None
    for pod in pods:
        if pod.metadata.name == resource_name:
            target_pod = pod
            break
        elif resource_name.endswith("*"):
            resource_name_prefix = resource_name[:-1]
            if pod.metadata.name.startswith(resource_name_prefix):
                target_pod = pod
                break
    return target_pod


def get_pods(resource_name_prefix: str, namespace: str) -> list[Any]:
    load_config()
    core_v1 = kubernetes_api(kubernetes.client.CoreV1Api)
    pods = core_v1.list_namespaced_pod(
        namespace=namespace, watch=False, _request_timeout=request_timeout()
    ).items
    target_pods: list[Any] = []
    for pod in pods:
        if pod.metadata.name.startswith(resource_name_prefix):
            target_pods.append(pod)
    return target_pods


def get_sts(resource_name: str, namespace: str) -> Any:
    load_config()
    apps_v1 = kubernetes_api(kubernetes.client.AppsV1Api)
    statefulsets = apps_v1.list_namespaced_stateful_set(
        namespace=namespace, watch=False, _request_timeout=request_timeout()
    ).items
    target_sts = None
    for sts in statefulsets:
        if sts.metadata.name == resource_name:
            target_sts = sts
    return target_sts


def get_pvc(resource_name: str, namespace: str) -> Any:
    load_config()
    core_v1 = kubernetes_api(kubernetes.client.CoreV1Api)
    pvcs = core_v1.list_namespaced_persistent_volume_claim(
        namespace=namespace, watch=False, _request_timeout=request_timeout()
    ).items
    target_pvc = None
    for pvc in pvcs:
        if pvc.metadata.name == resource_name:
            target_pvc = pvc
            break
        elif resource_name.endswith("*"):
            resource_name_prefix = resource_name[:-1]
            if pvc.metadata.name.startswith(resource_name_prefix):
                target_pvc = pvc
                break
    return target_pvc


def get_secret(resource_name: str, namespace: str) -> Any:
    load_config()
    core_v1 = kubernetes_api(kubernetes.client.CoreV1Api)
    secrets = core_v1.list_namespaced_secret(
        namespace=namespace, watch=False, _request_timeout=request_timeout()
    ).items
    for secret in secrets:
        if secret.metadata.name == resource_name:
            return secret
    return None


def get_service(resource_name: str, namespace: str) -> Any:
    load_config()
    core_v1 = kubernetes_api(kubernetes.client.CoreV1Api)
    services = core_v1.list_namespaced_service(
        namespace=namespace, watch=False, _request_timeout=request_timeout()
    ).items
    for service in services:
        if service.metadata.name == resource_name:
            return service
    return None


def get_custom_resource(
    custom_resource_type: str, resource_name: str, namespace: str
) -> Any:
    try:
        result = run_process(
            [
                "kubectl",
                "get",
                custom_resource_type,
                resource_name,
                "-o",
                "json",
                "-n",
                namespace,
            ],
            operation="read custom resource",
            category="request",
            capture_output=True,
            check=False,
            cwd=repository_root(),
        )
    except ProcessError:
        return None
    return json.loads(result.stdout) if result.returncode == 0 else None


class TestCmd:
    def __init__(self, cmd: Sequence[str], timeout: float) -> None:
        validate_timeouts({"command": timeout})
        self.cmd = cmd
        self.timeout = timeout

    def run(self) -> tuple[int, str]:
        try:
            result = run_process(
                self.cmd,
                operation="workload step",
                timeout=self.timeout,
                cwd=repository_root(),
                check=False,
            )
        except ProcessTimeout as error:
            return (2, f"Command timeout: {error}")
        if result.returncode:
            return (1, f"Command error: exit {result.returncode}; logs: {result.log}")
        return (0, NO_ERROR_MESSAGE)


class TestWait:
    def __init__(self, time_out: float) -> None:
        self.timeout = time_out

    def run(self) -> tuple[int, str]:
        log.info(f"wait for {self.timeout} seconds")
        time.sleep(self.timeout)
        return (0, NO_ERROR_MESSAGE)


class TestWaitForStatus:
    def __init__(
        self,
        resource_type: str,
        resource_name: str,
        status: str,
        timeout: float,
        namespace: str,
    ) -> None:
        self.resource_type = resource_type
        self.resource_name = resource_name
        self.status = status
        self.namespace = namespace
        self.timeout = timeout

    def check_pod(self) -> bool:
        try:
            pod = get_pod(self.resource_name, self.namespace)
        except POLL_ERRORS:
            log.warning("check pod failed; polling again", exc_info=True)
            return False
        if self.status == TERMINATED:
            if pod is None:
                return True
        elif self.status == RUNNING:
            if pod is not None and pod.status.phase == self.status:
                all_ready = True
                for container_status in pod.status.container_statuses:
                    if not container_status.ready:
                        all_ready = False
                if all_ready:
                    return True
        else:
            raise AssertionError("status not supported yet")
        return False

    def check_pvc(self) -> bool:
        try:
            pvc = get_pvc(self.resource_name, self.namespace)
        except POLL_ERRORS:
            log.warning("check pvc failed; polling again", exc_info=True)
            return False
        if self.status == TERMINATED:
            if pvc is None:
                return True
        elif self.status == BOUND:
            if pvc is not None and pvc.status.phase == self.status:
                return True
        else:
            raise AssertionError("status not supported yet")
        return False

    @bounded_wait
    def run(self) -> tuple[int, str]:
        s = time.monotonic()
        log.info(
            f"wait until {self.resource_type} {self.resource_name} becomes {self.status}..."
        )
        while True:
            duration = time.monotonic() - s
            if duration > self.timeout:
                error_message = (
                    f"Conditional wait timeout: {self.resource_name} does not become {self.status}"
                    f" within {int(self.timeout)} seconds"
                )
                log.info(error_message)
                return (1, error_message)
            if self.resource_type == POD:
                if self.check_pod():
                    break
            elif self.resource_type == PVC:
                if self.check_pvc():
                    break
            else:
                raise AssertionError("type not supported yet")
            time.sleep(5)
        time.sleep(5)
        log.info(f"wait takes {time.monotonic() - s:f} seconds")
        return (0, NO_ERROR_MESSAGE)


class TestWaitForNumber:
    def __init__(
        self,
        resource_type: str,
        resource_name_prefix: str,
        number: int,
        timeout: float,
        namespace: str,
    ) -> None:
        self.resource_type = resource_type
        self.resource_name_prefix = resource_name_prefix
        self.number = number
        self.namespace = namespace
        self.timeout = timeout

    def check_pod(self) -> bool:
        try:
            pods = get_pods(self.resource_name_prefix, self.namespace)
        except POLL_ERRORS:
            log.warning("check pod failed; polling again", exc_info=True)
            return False
        running_pods = []
        for pod in pods:
            if pod.status.phase == RUNNING:
                running_pods.append(pod)
        return len(running_pods) == self.number

    @bounded_wait
    def run(self) -> tuple[int, str]:
        s = time.monotonic()
        log.info(
            f"wait until the number of running {self.resource_type} {self.resource_name_prefix} becomes {self.number}..."
        )
        while True:
            duration = time.monotonic() - s
            if duration > self.timeout:
                error_message = (
                    f"Conditional wait timeout: {self.resource_name_prefix} does not become {self.number}"
                    f" within {int(self.timeout)} seconds"
                )
                log.info(error_message)
                return (1, error_message)
            if self.resource_type == POD:
                if self.check_pod():
                    break
            else:
                raise AssertionError("type not supported yet")
            time.sleep(5)
        time.sleep(5)
        log.info(f"wait takes {time.monotonic() - s:f} seconds")
        return (0, NO_ERROR_MESSAGE)


class TestWaitForStorage:
    def __init__(
        self,
        resource_type: str,
        resource_name: str,
        storage_size: str,
        timeout: float,
        namespace: str,
    ) -> None:
        self.resource_type = resource_type
        self.resource_name = resource_name
        self.storage_size = storage_size
        self.namespace = namespace
        self.timeout = timeout

    def check_sts(self) -> bool:
        sts = get_sts(self.resource_name, self.namespace)
        if sts is None:
            return False
        for volume_claim_template in sts.spec.volume_claim_templates:
            if (
                volume_claim_template.spec.resources.requests["storage"]
                == self.storage_size
            ):
                return True
        return False

    @bounded_wait
    def run(self) -> tuple[int, str]:
        s = time.monotonic()
        log.info(
            f"wait until {self.resource_type} {self.resource_name} has storage size {self.storage_size}..."
        )
        while True:
            duration = time.monotonic() - s
            if duration > self.timeout:
                error_message = (
                    f"Conditional wait timeout: {self.resource_name} does not have storage size {self.storage_size}"
                    f" within {int(self.timeout)} seconds"
                )
                log.info(error_message)
                return (1, error_message)
            if self.resource_type == STS:
                if self.check_sts():
                    break
            else:
                raise AssertionError("type not supported yet")
            time.sleep(5)
        time.sleep(5)
        log.info(f"wait takes {time.monotonic() - s:f} seconds")
        return (0, NO_ERROR_MESSAGE)


class TestWaitForExistence:
    def __init__(
        self,
        resource_type: str,
        resource_name: str,
        exist: bool,
        timeout: float,
        namespace: str,
    ) -> None:
        self.resource_type = resource_type
        self.resource_name = resource_name
        self.exist = exist
        self.namespace = namespace
        self.timeout = timeout

    def check_secret(self) -> bool:
        try:
            secret = get_secret(self.resource_name, self.namespace)
        except POLL_ERRORS:
            log.warning("check pvc failed; polling again", exc_info=True)
            return False
        if self.exist == EXIST:
            if secret is not None:
                return True
        elif secret is None:
            return True
        return False

    def check_service(self) -> bool:
        try:
            service = get_service(self.resource_name, self.namespace)
        except POLL_ERRORS:
            log.warning("check pvc failed; polling again", exc_info=True)
            return False
        if self.exist == EXIST:
            if service is not None:
                return True
        elif service is None:
            return True
        return False

    @bounded_wait
    def run(self) -> tuple[int, str]:
        s = time.monotonic()
        log.info(
            "wait until {} {} {}...".format(
                self.resource_type,
                self.resource_name,
                "created" if self.exist else "deleted",
            )
        )
        while True:
            duration = time.monotonic() - s
            if duration > self.timeout:
                error_message = (
                    f"Conditional wait timeout: {self.resource_name} does not become {('created' if self.exist else 'deleted')}"
                    f" within {int(self.timeout)} seconds"
                )
                log.info(error_message)
                return (1, error_message)
            if self.resource_type == SECRET:
                if self.check_secret():
                    break
            elif self.resource_type == SERVICE:
                if self.check_service():
                    break
            else:
                raise AssertionError("type not supported yet")
            time.sleep(5)
        time.sleep(5)
        log.info(f"wait takes {time.monotonic() - s:f} seconds")
        return (0, NO_ERROR_MESSAGE)


class TestWaitForCRConditions:
    def __init__(
        self,
        custom_resource_type: str,
        resource_name: str,
        conditions: Sequence[Sequence[Any]],
        timeout: float,
        namespace: str,
    ) -> None:
        self.custom_resource_type = custom_resource_type
        self.resource_name = resource_name
        self.conditions = conditions
        self.namespace = namespace
        self.timeout = timeout

    def check_cr_conditions(self, custom_resource: Any) -> bool:
        for condition in self.conditions:
            key_path = condition[0]
            desired_value = condition[1]
            key_path_tokens = key_path.split("/")
            inner_resource = custom_resource
            for token in key_path_tokens:
                if not token in inner_resource:
                    return False
                inner_resource = inner_resource[token]
            if inner_resource != desired_value:
                return False
        return True

    @bounded_wait
    def run(self) -> tuple[int, str]:
        s = time.monotonic()
        log.info(
            f"wait until {self.custom_resource_type} {self.resource_name} {self.conditions}..."
        )
        while True:
            duration = time.monotonic() - s
            if duration > self.timeout:
                error_message = (
                    f"Conditional wait timeout: {self.resource_name} does not achieve {self.conditions}"
                    f" within {int(self.timeout)} seconds"
                )
                log.info(error_message)
                return (1, error_message)
            custom_resource = get_custom_resource(
                self.custom_resource_type, self.resource_name, self.namespace
            )
            if custom_resource is None:
                time.sleep(1)
                continue
            if self.check_cr_conditions(custom_resource):
                break
            time.sleep(5)
        time.sleep(5)
        log.info(f"wait takes {time.monotonic() - s:f} seconds")
        return (0, NO_ERROR_MESSAGE)


class BuiltInWorkLoad:
    def __init__(self, final_grace_period: float) -> None:
        self.work_list: list[Step] = []
        self.final_grace_period = final_grace_period

    def cmd(self, cmd: Sequence[str], *, timeout: float | None = None) -> Self:
        test_cmd = TestCmd(
            cmd,
            timeout=common_config.workload_command_wait_timeout
            if timeout is None
            else timeout,
        )
        self.work_list.append(test_cmd)
        return self

    def wait_for_pod_number(
        self,
        pod_name_prefix: str,
        number: int,
        timeout: float = common_config.workload_conditional_wait_timeout,
        namespace: str = common_config.namespace,
    ) -> Self:
        test_wait = TestWaitForNumber(POD, pod_name_prefix, number, timeout, namespace)
        self.work_list.append(test_wait)
        return self

    def wait_for_pod_status(
        self,
        pod_name: str,
        status: str,
        timeout: float = common_config.workload_conditional_wait_timeout,
        namespace: str = common_config.namespace,
    ) -> Self:
        test_wait = TestWaitForStatus(POD, pod_name, status, timeout, namespace)
        self.work_list.append(test_wait)
        return self

    def wait_for_pvc_status(
        self,
        pvc_name: str,
        status: str,
        timeout: float = common_config.workload_conditional_wait_timeout,
        namespace: str = common_config.namespace,
    ) -> Self:
        test_wait = TestWaitForStatus(PVC, pvc_name, status, timeout, namespace)
        self.work_list.append(test_wait)
        return self

    def wait_for_secret_existence(
        self,
        secret_name: str,
        exist: bool,
        timeout: float = common_config.workload_conditional_wait_timeout,
        namespace: str = common_config.namespace,
    ) -> Self:
        test_wait = TestWaitForExistence(SECRET, secret_name, exist, timeout, namespace)
        self.work_list.append(test_wait)
        return self

    def wait_for_service_existence(
        self,
        service_name: str,
        exist: bool,
        timeout: float = common_config.workload_conditional_wait_timeout,
        namespace: str = common_config.namespace,
    ) -> Self:
        test_wait = TestWaitForExistence(
            SERVICE, service_name, exist, timeout, namespace
        )
        self.work_list.append(test_wait)
        return self

    def wait_for_sts_storage_size(
        self,
        sts_name: str,
        storage_size: str,
        timeout: float = common_config.workload_conditional_wait_timeout,
        namespace: str = common_config.namespace,
    ) -> Self:
        test_wait = TestWaitForStorage(STS, sts_name, storage_size, timeout, namespace)
        self.work_list.append(test_wait)
        return self

    def wait_for_cr_condition(
        self,
        custom_resource_type: str,
        resource_name: str,
        conditions: Sequence[Sequence[Any]],
        timeout: float = common_config.workload_conditional_wait_timeout,
        namespace: str = common_config.namespace,
    ) -> Self:
        test_wait = TestWaitForCRConditions(
            custom_resource_type, resource_name, conditions, timeout, namespace
        )
        self.work_list.append(test_wait)
        return self

    def wait(self, seconds: float) -> Self:
        test_wait = TestWait(seconds)
        self.work_list.append(test_wait)
        return self

    def run(self, output_file: str) -> None:
        # This is the entry point of each legacy workload script, whose stdout
        # becomes the workload log.
        logging.basicConfig(
            level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout
        )
        with (
            execution(
                common_config.process_timeouts, Path(output_file).parent / "commands"
            ),
            open(output_file, "w") as f,
        ):
            for work in self.work_list:
                return_code, error_message = work.run()
                if return_code != 0:
                    log.info(error_message)
                    f.write(error_message + "\n")
                    if return_code == 2:
                        return
            log.info(f"wait for final grace period {self.final_grace_period} seconds")
            time.sleep(self.final_grace_period)
            f.write("FINISH-SIEVE-TEST\n")


def new_built_in_workload(final_grace_period: float = 50) -> BuiltInWorkLoad:
    workload = BuiltInWorkLoad(final_grace_period)
    return workload
