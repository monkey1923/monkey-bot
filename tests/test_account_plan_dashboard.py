import unittest
from pathlib import Path


class AccountPlanDashboardTests(unittest.TestCase):
    def test_control_center_has_per_account_operating_plan_controls(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "index.html").read_text()
        for element_id in (
            "account-plan-form", "plan-account", "plan-daily",
            "plan-nests", "plan-nest-target", "plan-queen-level",
            "plan-queen-target",
        ):
            self.assertIn(f'id="{element_id}"', html)
        self.assertIn("daily_enabled", html)
        self.assertIn("nest_goal_enabled", html)
        self.assertIn("Queen 15", html)
        self.assertIn("Queen 24", html)
        self.assertIn("Queen 37", html)
        self.assertIn("Queen 40", html)

    def test_account_plan_is_saved_through_authenticated_api_helper(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "index.html").read_text()
        self.assertIn("'/api/accounts/'+encodeURIComponent(accountId)+'/plan'", html)
        self.assertIn("await api(", html)


if __name__ == "__main__":
    unittest.main()
