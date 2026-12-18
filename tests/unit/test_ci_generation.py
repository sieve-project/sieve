import os
import tempfile
import unittest
from pathlib import Path

import yaml

from sieve_tool.devtools import ci

from support import ROOT


class WorkflowGenerationTests(unittest.TestCase):
    def test_committed_workflows_match_generator(self):
        original = Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            try:
                os.chdir(directory)
                workflows = Path(".github/workflows")
                workflows.mkdir(parents=True)
                ci.generate_workflows(workflows)
                for path in workflows.glob("*.yml"):
                    self.assertEqual(
                        yaml.safe_load(path.read_text()),
                        yaml.safe_load((ROOT / path).read_text()),
                        str(path),
                    )
                builds = yaml.safe_load(
                    (workflows / "instrumented-builds.yml").read_text()
                )
                self.assertEqual(list(builds["jobs"]), list(ci.BUILD_CHECK_OPERATORS))
                paths = builds["on"]["pull_request"]["paths"]
                self.assertIn(".github/workflows/instrumented-builds.yml", paths)
                self.assertIn("go/**", paths)
                for name, job in builds["jobs"].items():
                    with self.subTest(operator=name):
                        self.assertTrue((ROOT / "controllers" / name).is_dir())
                        steps = [step.get("name", "") for step in job["steps"]]
                        self.assertEqual(
                            [s for s in steps if s.startswith("Build Image - ")],
                            ["Build Image - learn", "Build Image - test"],
                        )
                        self.assertNotIn("Install Kind", steps)
                        self.assertNotIn("Setup GitHub Package Registry", steps)
                        upload = job["steps"][-1]
                        self.assertEqual(upload["if"], "failure()")
                        self.assertTrue(upload["with"]["include-hidden-files"])
            finally:
                os.chdir(original)


if __name__ == "__main__":
    unittest.main()
