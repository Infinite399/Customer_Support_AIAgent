"""Mock tools can be called without the turn loop."""

import unittest

from api.tools import execute_action, get_contract, get_subscription, get_tier_docs, verify_user
from api.tools.catalog import verify_identity


class ToolTests(unittest.TestCase):
    def test_verify_user_accepts_email_or_customer_id(self) -> None:
        by_email = verify_user(session_id="s1", claimed_email="ava@northstar.example", verification_secret="4242")
        by_id = verify_identity(session_id="s1", claimed_customer_id="cus_leo", verification_secret="1881")
        self.assertEqual(by_email, {"verified": True, "customer_id": "cus_ava", "display_name": "Ava"})
        self.assertEqual(by_id["customer_id"], "cus_leo")
        self.assertNotIn("4242", str(by_email))

    def test_verify_failure_does_not_say_which_field_was_wrong(self) -> None:
        failed = verify_user(session_id="s1", claimed_email="ava@northstar.example", verification_secret="0000")
        self.assertEqual(failed, {"verified": False, "reason": "not confirmed"})

    def test_subscription_and_contract_match_the_fixtures(self) -> None:
        self.assertEqual(get_subscription(customer_id="cus_ava"), {"tier": "pro", "renews_on": "2026-03-01", "seats": 5})
        self.assertEqual(get_contract(customer_id="cus_mia")["status"], "past_due")

    def test_execute_action_rejects_past_due_and_replays_the_same_code(self) -> None:
        blocked = execute_action(customer_id="cus_mia", action="resend_invoice", params={"invoice_id": "last_month"}, idempotency_key="s:resend:1")
        self.assertEqual(blocked["status"], "rejected")
        first = execute_action(customer_id="cus_ava", action="send_password_reset", params={}, idempotency_key="s:reset:1")
        second = execute_action(customer_id="cus_ava", action="send_password_reset", params={}, idempotency_key="s:reset:1")
        self.assertEqual(first["status"], "completed")
        self.assertEqual(second["confirmation_code"], first["confirmation_code"])

    def test_tier_docs_hide_enterprise_only_articles_from_pro(self) -> None:
        result = get_tier_docs(query="Can I add seats on Pro?", tier="pro")
        titles = [passage["title"] for passage in result["passages"]]
        self.assertIn("Plan changes", titles)
        self.assertNotIn("Seat changes", titles)
        self.assertLessEqual(len(result["passages"]), 4)
        self.assertIn("score", result["passages"][0])

    def test_timeout_mode_raises_and_unavailable_mode_fails(self) -> None:
        with self.assertRaises(TimeoutError):
            get_contract(customer_id="cus_ava", simulate="timeout")
        failed = execute_action(
            customer_id="cus_ava",
            action="send_password_reset",
            params={},
            idempotency_key="s:reset:fail",
            simulate="unavailable",
        )
        self.assertEqual(failed, {"status": "failed", "retryable": False})


if __name__ == "__main__":
    unittest.main()
