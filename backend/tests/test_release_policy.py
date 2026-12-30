import unittest
from app.agents.release_policy import release_blocker


class ReleasePolicyTests(unittest.TestCase):
    def setUp(self):
        self.state = {
            "human_approved": True,
            "errors": [],
            "review_result": {"verdict": "approve"},
            "codegen_result": {
                "files": [{"path": "example.py", "action": "create", "content": "x=1"}]
            },
        }

    def test_valid_state(self):
        self.assertIsNone(release_blocker(self.state))

    def test_unapproved(self):
        for value in (False, None, "true", 1):
            with self.subTest(value=value):
                self.assertIsNotNone(
                    release_blocker(dict(self.state, human_approved=value))
                )

    def test_agent_error(self):
        self.assertIsNotNone(
            release_blocker(dict(self.state, errors=[{"agent": "testing"}]))
        )

    def test_review_failure(self):
        for review in ({}, None, {"verdict": "reject"}, {"verdict": "request_changes"}):
            with self.subTest(review=review):
                self.assertIsNotNone(
                    release_blocker(dict(self.state, review_result=review))
                )

    def test_no_files(self):
        self.assertIsNotNone(
            release_blocker(dict(self.state, codegen_result={"files": []}))
        )


if __name__ == "__main__":
    unittest.main()
