"""Account sign-ups and sign-ins on sites get the browser tools, typos and all,
while building login features stays coding."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from core import agent
from core.classifier import classify_task


class AccountRoutingTest(unittest.TestCase):
    def test_site_account_requests_get_the_browser(self):
        for message in ["createa an account on medium.com for me ,,,", "make me an acount on twitter",
                        "sign me up on example.com", "Create an account for me on http://127.0.0.1:8099/",
                        "fill out the application form on commonapp.org", "register me at the gym portal",
                        "please create an account for me on github"]:
            with self.subTest(message=message):
                self.assertEqual(classify_task(message).task_type, "web_research")

    def test_building_login_features_is_still_coding(self):
        for message in ["build a sign up page for my app", "fix the login function in auth.py",
                        "create an account system for my website", "add login to the app"]:
            with self.subTest(message=message):
                self.assertEqual(classify_task(message).task_type, "coding")

    def test_prompt_says_websites_are_usable(self):
        self.assertIn("Never say you cannot use websites", agent.SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
