"""The workflow file itself: owner gate, environment, artifact name, no unpinned actions."""
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
WF_PATH = ROOT / ".github/workflows/ocr-passb-batch.yml"
WF = yaml.safe_load(WF_PATH.read_text())
SRC = WF_PATH.read_text()


class Workflow(unittest.TestCase):
    def test_manual_only(self):
        # PyYAML 1.1 loads the key `on` as True
        self.assertEqual(list(WF.get(True, WF.get("on", {}))), ["workflow_dispatch"])
        self.assertRegex(SRC, r"(?m)^on:\n  workflow_dispatch:")
        self.assertNotIn("schedule:", SRC)
        self.assertNotIn("pull_request:", SRC)

    def test_owner_gate_covers_reruns(self):
        cond = WF["jobs"]["run"]["if"]
        self.assertIn("github.event.sender.login == github.repository_owner", cond)
        self.assertIn("github.triggering_actor == github.repository_owner", cond)
        self.assertIn("github.repository == 'elcafe7/spurgeon-json'", cond)

    def test_environment_and_permissions(self):
        job = WF["jobs"]["run"]
        self.assertEqual(job["environment"], "gemini-batch")
        self.assertEqual(WF["permissions"], {"contents": "read"})
        self.assertEqual(job["permissions"], {"contents": "read"})
        # the key is still read from secrets.GEMINI_API_KEY (environment secret of the same name)
        refs = re.findall(r"secrets\.([A-Z0-9_]+)", SRC)
        self.assertEqual(set(refs), {"GEMINI_API_KEY"})

    def test_artifact_name_is_fixed_plus_run_id(self):
        step = next(s for s in WF["jobs"]["run"]["steps"] if s.get("uses", "").startswith("actions/upload-artifact@"))
        self.assertEqual(step["with"]["name"], "ocr-passb-${{ github.run_id }}")
        self.assertNotIn("inputs.volume", step["with"]["name"])
        self.assertEqual(step.get("if"), "always()")

    def test_actions_are_pinned_by_sha(self):
        for s in WF["jobs"]["run"]["steps"]:
            uses = s.get("uses")
            if uses:
                self.assertRegex(uses, r"^actions/[a-z0-9-]+@[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
