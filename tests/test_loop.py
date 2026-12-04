"""The turn loop decides tools, retrieval, confirmation, and escalation without a live model."""

import unittest
from datetime import timedelta

from api.graph import TurnDeps, new_session, stream_turn
from api.graph.state import utcnow
from api.rag.models import GroundingResult, ScoredPassage


class LoopTests(unittest.TestCase):
    def test_policy_question_uses_rag_and_does_not_act(self) -> None:
        tools = _Tools()
        session, reply, events = _run(
            "Can I add seats on Pro?",
            tools,
            retrieve=_grounded("Adding or removing seats is an Enterprise change."),
        )
        self.assertEqual(tools.calls["verify_identity"], [])
        self.assertEqual(tools.calls["execute_action"], [])
        self.assertIn("Enterprise change", reply)
        self.assertIn('According to "Plan changes"', reply)
        self.assertIsNone(session["pending_action"])
        self.assertEqual(session["retrievals"][0]["gate"], "pass")
        self.assertTrue(any(event["type"] == "step" and event["name"] == "retrieve" for event in events))

    def test_missing_identity_asks_one_question_and_calls_nothing(self) -> None:
        tools = _Tools()
        session, reply, _events = _run("What plan am I on?", tools, retrieve=_grounded("unused"))
        self.assertIn("email", reply.lower())
        self.assertEqual(tools.calls["verify_identity"], [])
        self.assertEqual(session["retrievals"], [])
        self.assertEqual(len(session["messages"]), 2)

    def test_account_question_verifies_then_reads_the_plan(self) -> None:
        tools = _Tools()
        _session, reply, events = _run(
            "What plan am I on? ava@northstar.example 4242",
            tools,
            retrieve=_grounded("unused"),
        )
        self.assertEqual([call["claimed_email"] for call in tools.calls["verify_identity"]], ["ava@northstar.example"])
        self.assertEqual(len(tools.calls["get_subscription"]), 1)
        self.assertEqual(len(tools.calls["get_contract"]), 1)
        self.assertIn("pro", reply)
        self.assertIn("2026-03-01", reply)
        self.assertLess(_index(events, "step", "started", "verify_identity"), _index(events, "tool", "succeeded", "verify_identity"))

    def test_two_wrong_secrets_escalate(self) -> None:
        tools = _Tools()
        session, first, _events = _run("What plan am I on? ava@northstar.example 0000", tools, retrieve=_grounded("unused"))
        self.assertIn("one more time", first)
        self.assertIsNone(session["escalation"])
        session, second, events = _run(
            "What plan am I on? ava@northstar.example 0000",
            tools,
            session=session,
            turn_id="t2",
            retrieve=_grounded("unused"),
        )
        self.assertEqual(session["escalation"]["reason"], "identity_failed")
        self.assertIn("specialist", second)
        self.assertTrue(any(event["type"] == "escalation" for event in events))
        self.assertNotIn("0000", second)

    def test_action_waits_for_yes_then_executes_once(self) -> None:
        tools = _Tools()
        session, ask, _events = _run(
            "Resend last month's invoice ava@northstar.example 4242",
            tools,
            retrieve=_grounded("Pro can resend an invoice when the contract is active."),
        )
        self.assertIn("Should I go ahead?", ask)
        self.assertEqual(tools.calls["execute_action"], [])
        key = session["pending_action"]["idempotency_key"]
        session, done, _events = _run("yes", tools, session=session, turn_id="t2", retrieve=_grounded("unused"))
        self.assertEqual(len(tools.calls["execute_action"]), 1)
        self.assertEqual(tools.calls["execute_action"][0]["idempotency_key"], key)
        self.assertIn("NC-100", done)
        self.assertIsNone(session["pending_action"])
        session, _again, _events = _run("yes", tools, session=session, turn_id="t3", retrieve=_grounded("unused"))
        self.assertEqual(len(tools.calls["execute_action"]), 1)

    def test_past_due_does_not_execute(self) -> None:
        tools = _Tools(contract_status="past_due")
        _session, reply, _events = _run(
            "Resend last month's invoice mia@northstar.example 9000",
            tools,
            retrieve=_grounded("A past-due contract cannot resend an invoice."),
        )
        self.assertEqual(tools.calls["execute_action"], [])
        self.assertIn("past_due", reply)
        self.assertIn("specialist", reply.lower())

    def test_low_confidence_escalates_without_a_policy_claim(self) -> None:
        tools = _Tools()
        session, reply, events = _run("Do you support widgets?", tools, retrieve=_miss())
        self.assertFalse(tools.calls["verify_identity"])
        self.assertEqual(session["escalation"]["reason"], "low_confidence")
        self.assertIn("don't have a confirmed answer", reply)
        self.assertIn("specialist", reply)
        self.assertEqual(events[-1]["type"], "done")
        self.assertLessEqual(len(session["summary"].split()), 80)

    def test_fresh_account_tools_are_skipped(self) -> None:
        tools = _Tools()
        session = new_session("s1")
        session["identity_status"] = "verified"
        session["customer_id"] = "cus_ava"
        session["subscription_tier"] = "pro"
        session["contract_status"] = "active"
        stamp = utcnow().isoformat()
        session["tool_results"] = [
            _stored("verify_identity", {"claimed_email": "ava@northstar.example"}, {"verified": True, "customer_id": "cus_ava"}, stamp),
            _stored("get_subscription", {"customer_id": "cus_ava"}, {"tier": "pro", "renews_on": "2026-03-01", "seats": 5}, stamp),
            _stored("get_contract", {"customer_id": "cus_ava"}, {"status": "active", "plan_name": "Pro", "ends_on": "2026-12-01"}, stamp),
        ]
        _session, reply, events = _run("What plan am I on?", tools, session=session, retrieve=_grounded("unused"))
        self.assertEqual(tools.calls["verify_identity"], [])
        self.assertEqual(tools.calls["get_subscription"], [])
        self.assertIn("pro", reply)
        self.assertTrue(any(event["type"] == "step" and event["status"] == "skipped" for event in events))

    def test_out_of_scope_skips_tools_and_retrieval(self) -> None:
        tools = _Tools()
        called = {"n": 0}

        def retrieve(*_args, **_kwargs):
            called["n"] += 1
            return _miss()

        session, reply, _events = _run("Can you give me medical advice?", tools, retrieve=retrieve)
        self.assertEqual(called["n"], 0)
        self.assertEqual(tools.calls["verify_identity"], [])
        self.assertEqual(session["escalation"]["reason"], "out_of_scope")
        self.assertIn("specialist", reply)

    def test_policy_turn_calls_tier_docs_and_the_confidence_gate(self) -> None:
        tools = _Tools()
        seen = {}

        def docs(*, query, tier=None, top_k=4, simulate=None):
            seen["query"] = query
            seen["tier"] = tier
            return {"passages": [{"id": "plan-changes", "title": "Plan changes", "text": "Seats are enterprise.", "source_url": "/help/plan-changes", "score": 0.9}]}

        session, reply, events = _run(
            "Can I add seats on Pro?",
            tools,
            retrieve=_grounded("Adding or removing seats is an Enterprise change."),
            get_tier_docs=docs,
        )
        self.assertEqual(seen["query"], "Can I add seats on Pro?")
        self.assertTrue(any(event["type"] == "tool" and event["name"] == "get_tier_docs" and event["status"] == "succeeded" for event in events))
        self.assertTrue(any(event["type"] == "step" and event["name"] == "retrieve" for event in events))
        self.assertIn("Enterprise change", reply)
        self.assertEqual(session["tool_results"][-1]["name"], "get_tier_docs")
        self.assertIsNone(session["escalation"])

    def test_voice_turn_reuses_the_chat_account(self) -> None:
        tools = _Tools()
        session, _reply, _events = _run(
            "What plan am I on? ava@northstar.example 4242",
            tools,
            retrieve=_grounded("unused"),
        )
        session, spoken, _events = _run(
            "What plan am I on?",
            tools,
            session=session,
            turn_id="t2",
            channel="voice",
            retrieve=_grounded("unused"),
        )
        self.assertEqual(len(tools.calls["verify_identity"]), 1)
        self.assertIn("pro", spoken)
        self.assertEqual(session["channel"], "mixed")
        self.assertEqual([message["channel"] for message in session["messages"] if message["role"] == "user"], ["chat", "voice"])

    def test_low_confidence_does_not_trap_the_next_turn(self) -> None:
        tools = _Tools()
        session, refused, events = _run("Do you support widgets?", tools, retrieve=_miss())
        self.assertEqual(session["escalation"]["reason"], "low_confidence")
        self.assertIn("don't have a confirmed answer", refused)
        self.assertTrue(any(event["type"] == "escalation" for event in events))
        session, answered, _events = _run(
            "Can I add seats on Pro?",
            tools,
            session=session,
            turn_id="t2",
            channel="voice",
            retrieve=_grounded("Adding or removing seats is an Enterprise change."),
        )
        self.assertIsNone(session["escalation"])
        self.assertIn("Enterprise change", answered)

    def test_tool_timeout_retries_once_then_escalates(self) -> None:
        tools = _Tools(contract_failures=2)
        session, reply, events = _run(
            "What plan am I on? ava@northstar.example 4242",
            tools,
            retrieve=_grounded("unused"),
        )
        self.assertEqual(len(tools.calls["get_contract"]), 2)
        self.assertEqual(session["escalation"]["reason"], "tool_unavailable")
        self.assertIn("couldn't reach contract lookup", reply)
        self.assertNotIn("active", reply.lower())
        self.assertTrue(any(event["type"] == "tool" and event["name"] == "get_contract" and event["status"] == "failed" for event in events))


def _run(text, tools, *, retrieve, session=None, turn_id="t1", channel="chat", get_tier_docs=None):
    if not callable(retrieve):
        result = retrieve

        def retrieve(*_args, **_kwargs):
            return result

    deps = TurnDeps(
        verify_identity=tools.verify_identity,
        get_subscription=tools.get_subscription,
        get_contract=tools.get_contract,
        execute_action=tools.execute_action,
        retrieve=retrieve,
        get_tier_docs=get_tier_docs,
        tool_ttl=timedelta(minutes=15),
    )
    stream = stream_turn(session or new_session("s1"), text, turn_id=turn_id, channel=channel, deps=deps)
    events = list(stream)
    return stream.session, stream.reply, events


def _index(events, kind, status, name) -> int:
    for index, event in enumerate(events):
        if event.get("type") == kind and event.get("status") == status and event.get("name") == name:
            return index
    raise AssertionError(f"missing {kind} {name} {status}")


def _stored(name, args, result, stamp) -> dict:
    return {"name": name, "args": args, "result": result, "status": "succeeded", "latency_ms": 1, "created_at": stamp}


def _grounded(sentence: str) -> GroundingResult:
    passage = ScoredPassage(
        id="p1",
        title="Plan changes",
        heading="Plan changes / Seats",
        text=f"Plan changes / Seats\n\n{sentence}",
        source_url="/help/plan-changes",
        score=0.81,
        tier=("all",),
        area="billing",
    )
    return GroundingResult(
        confident=True,
        gate="pass",
        reason=None,
        query=sentence,
        rewritten_query=None,
        passages=(passage,),
        top_score=0.81,
        attempts=1,
    )


def _miss() -> GroundingResult:
    return GroundingResult(
        confident=False,
        gate="fail",
        reason="low_confidence",
        query="widgets",
        rewritten_query="widgets exact policy",
        passages=(),
        top_score=0.2,
        attempts=2,
    )


class _Tools:
    def __init__(self, contract_status: str = "active", contract_failures: int = 0) -> None:
        self.contract_status = contract_status
        self.contract_failures = contract_failures
        self.calls = {name: [] for name in ("verify_identity", "get_subscription", "get_contract", "execute_action")}

    def verify_identity(self, **kwargs):
        self.calls["verify_identity"].append(kwargs)
        if kwargs.get("verification_secret") == "4242" and str(kwargs.get("claimed_email")).startswith("ava"):
            return {"verified": True, "customer_id": "cus_ava", "display_name": "Ava"}
        if kwargs.get("verification_secret") == "9000":
            return {"verified": True, "customer_id": "cus_mia", "display_name": "Mia"}
        return {"verified": False, "reason": "no match"}

    def get_subscription(self, **kwargs):
        self.calls["get_subscription"].append(kwargs)
        tier = "pro"
        return {"tier": tier, "renews_on": "2026-03-01", "seats": 5}

    def get_contract(self, **kwargs):
        self.calls["get_contract"].append(kwargs)
        if len(self.calls["get_contract"]) <= self.contract_failures:
            raise TimeoutError("contract tool timed out")
        return {"status": self.contract_status, "plan_name": "Pro", "ends_on": "2026-12-01"}

    def execute_action(self, **kwargs):
        self.calls["execute_action"].append(kwargs)
        return {"status": "completed", "confirmation_code": "NC-100", "summary": "The invoice was resent."}


if __name__ == "__main__":
    unittest.main()
