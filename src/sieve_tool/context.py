"""Settings for one Sieve run, derived from the profile, workload and plan."""

import os

from sieve_tool.config import CommonConfig, ControllerConfig
from sieve_tool.constants import RunMode
from sieve_tool.plans import load_plan


class TestContext:
    def __init__(
        self,
        controller: str,
        controller_config_dir: str,
        test_workload: str,
        mode: str,
        postprocess: bool,
        build_oracle: bool,
        original_test_plan: str,
        test_plan: str,
        result_root_dir: str,
        result_dir: str,
        oracle_dir: str,
        container_registry: str,
        image_tag: str,
        num_apiservers: int,
        num_workers: int,
        use_csi_driver: bool,
        common_config: CommonConfig,
        controller_config: ControllerConfig,
    ) -> None:
        self.controller = controller
        self.controller_config_dir = controller_config_dir
        self.test_workload = test_workload
        self.mode = mode
        self.postprocess = postprocess
        self.build_oracle = build_oracle
        self.original_test_plan = original_test_plan
        self.test_plan = test_plan
        self.result_root_dir = result_root_dir
        self.result_dir = result_dir
        self.oracle_dir = oracle_dir
        self.container_registry = container_registry
        self.image_tag = image_tag
        self.num_apiservers = num_apiservers
        self.num_workers = num_workers
        self.use_csi_driver_for_ref = use_csi_driver
        self.use_csi_driver = use_csi_driver
        self.common_config = common_config
        self.controller_config = controller_config
        self.test_plan_content: dict[str, object] | None = None
        self.action_types: list[str] = []
        if self.mode == RunMode.TEST:
            plan = load_plan(original_test_plan)
            self.test_plan_content = plan.to_dict()
            if plan.actions is not None:
                for action in plan.actions:
                    self.action_types.append(action.action_type)
            if "reconnectController" in self.action_types:
                self.num_apiservers = max(self.num_apiservers, 3)
            if self.num_apiservers > 1:
                # csi driver can only work with one apiserver so it cannot be enabled here
                self.use_csi_driver = False
            elif self.use_csi_driver:
                self.num_apiservers = 1
                self.num_workers = 0


def first_pass_learn_result_dir(learn_result_dir: str) -> str:
    learn_prev_res_dir = os.path.join(
        os.path.dirname(learn_result_dir),
        RunMode.LEARN + "_prev",
    )
    return learn_prev_res_dir
