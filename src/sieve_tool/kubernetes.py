"""Synchronous SDK calls with socket and wall-clock deadlines, without retries."""

from collections.abc import Callable
from typing import Any

import kubernetes

from sieve_tool.process import limit, request_timeout, wall_timeout


class BoundedAPI:
    def __init__(self, client: object) -> None:
        self._client = client

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._client, name)
        if not callable(value):
            return value

        def call(*args: Any, **kwargs: Any) -> Any:
            if kwargs.get("async_req"):
                raise ValueError("Bounded Kubernetes calls must be synchronous")
            kwargs.setdefault("_request_timeout", request_timeout())
            with wall_timeout("Kubernetes " + name, limit("request")):
                return value(*args, **kwargs)

        return call


def load_config() -> None:
    with wall_timeout("load Kubernetes configuration", limit("request")):
        kubernetes.config.load_kube_config()  # type: ignore[no-untyped-call]  # the client leaves it unannotated


def api(api_type: Callable[..., object]) -> BoundedAPI:
    configuration = kubernetes.client.Configuration.get_default_copy()
    configuration.retries = 0
    return BoundedAPI(api_type(api_client=kubernetes.client.ApiClient(configuration)))
