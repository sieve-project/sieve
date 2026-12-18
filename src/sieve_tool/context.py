"""Settings for one Sieve run, derived from the profile, workload and plan."""

import os

from sieve_tool.config import CommonConfig, ControllerConfig
from sieve_tool.constants import RunMode
from sieve_tool.plans import load_plan


class TestContext:
    def __init__(
        self,
        controller,
        controller_config_dir,
        test_workload,
        mode,
        postprocess,
        build_oracle,
        original_test_plan,
        test_plan,
        result_root_dir,
        result_dir,
        oracle_dir,
        container_registry,
        image_tag,
        num_apiservers,
        num_workers,
        use_csi_driver,
        common_config: CommonConfig,
        controller_config: ControllerConfig,
    ):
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
        self.test_plan_content = None
        self.action_types = []
        if self.mode == RunMode.TEST:
            self.test_plan_content = load_plan(original_test_plan).to_dict()
            if self.test_plan_content["actions"] is not None:
                for action in self.test_plan_content["actions"]:
                    self.action_types.append(action["actionType"])
            if "reconnectController" in self.action_types:
                if self.num_apiservers < 3:
                    self.num_apiservers = 3
            if self.num_apiservers > 1:
                # csi driver can only work with one apiserver so it cannot be enabled here
                self.use_csi_driver = False
            elif self.use_csi_driver:
                self.num_apiservers = 1
                self.num_workers = 0


def first_pass_learn_result_dir(learn_result_dir):
    learn_prev_res_dir = os.path.join(
        os.path.dirname(learn_result_dir),
        RunMode.LEARN + "_prev",
    )
    return learn_prev_res_dir
