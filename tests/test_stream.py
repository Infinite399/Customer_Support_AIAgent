"""SSE session stream: progress, trace, memory, timeouts, and tool failure."""

import json
import os
import threading
import time
import unittest

from fastapi.testclient import TestClient

from api.app import create_app
from api.graph import TurnDeps
from api.session import MemorySessionStore
from api.tools.catalog import execute_action, get_contract, get_subscription, verify_identity


class StreamTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = MemorySessionStore()
        self.client = TestClient(create_app(self.store))
        self._faults = os.environ.get("ENABLE_FAULTS")
        self._price_in = os.environ.get("PRICE_IN")
        self._price_out = os.environ.get("PRICE_OUT")
        os.environ["PRICE_IN"] = "2"
        os.environ["PRICE_OUT"] = "8"

    def tearDown(self) -> None:
        _restore("ENABLE_FAULTS", self._faults)
        _restore("PRICE_IN", self._price_in)
        _restore("PRICE_OUT", self._price_out)

    def test_stream_includes_steps_tokens_and_a_cost_estimate(self) -> None:
        session_id = self.client.post("/sessions").json()["session_id"]
        posted = self.client.post(f"/sessions/{session_id}/turns", json={"text": "Can I add seats on Pro?", "channel": "chat"})
        self.assertEqual(posted.status_code, 202)
        events = _read(self.client, session_id)
        names = [name for name, _data in events]
        self.assertIn("step", names)
        self.assertIn("token", names)
        self.assertIn("trace", names)
        self.assertEqual(names[-1], "done")
        step = next(data for name, data in events if name == "step")
        self.assertIn("label", step)
        self.assertIn("status", step)
        trace = next(data for name, data in events if name == "trace")
        self.assertGreater(trace["usage"]["output_tokens"], 0)
        self.assertIsNotNone(trace["cost_usd"])
        self.assertEqual(trace["cost_label"], "estimate")
        self.assertTrue(any(item["latency_ms"] is not None for item in trace["steps"]))
        self.assertTrue(trace["summary"])
        self.assertIn("gate", trace["retrieval"])
        saved = self.client.get(f"/sessions/{session_id}").json()
        self.assertEqual(len(saved["messages"]), 2)

    def test_blank_text_is_rejected(self) -> None:
        session_id = self.client.post("/sessions").json()["session_id"]
        missing = self.client.post(f"/sessions/{session_id}/turns", json={"text": " ", "channel": "chat"})
        unknown = self.client.post("/sessions/missing/turns", json={"text": "hello", "channel": "chat"})
        self.assertEqual(missing.status_code, 422)
        self.assertEqual(unknown.status_code, 404)

    def test_session_remembers_the_confirmed_action(self) -> None:
        session_id = self.client.post("/sessions").json()["session_id"]
        self.client.post(
            f"/sessions/{session_id}/turns",
            json={"text": "Resend last month's invoice ava@northstar.example 4242", "channel": "chat"},
        )
        first = _read(self.client, session_id)
        self.assertIn("Should I go ahead?", _text(first))
        self.client.post(f"/sessions/{session_id}/turns", json={"text": "yes", "channel": "chat"})
        second = _read(self.client, session_id, done_count=2)
        self.assertIn("Confirmation code", _text(second))
        saved = self.client.get(f"/sessions/{session_id}").json()
        self.assertEqual(saved["customer_id"], "cus_ava")
        self.assertIsNone(saved["pending_action"])

    def test_tool_failure_keeps_the_session_usable(self) -> None:
        os.environ["ENABLE_FAULTS"] = "1"
        session_id = self.client.post("/sessions").json()["session_id"]
        failed = self.client.post(
            f"/sessions/{session_id}/turns",
            json={"text": "What plan am I on? ava@northstar.example 4242", "channel": "chat"},
            headers={"X-Simulate-Failure": "tool:get_contract"},
        )
        self.assertEqual(failed.status_code, 202)
        events = _read(self.client, session_id)
        self.assertTrue(any(name == "tool" and data.get("name") == "get_contract" and data.get("status") == "failed" for name, data in events))
        self.assertIn("contract lookup", _text(events).lower())
        self.assertEqual(events[-1][0], "done")
        again = self.client.post(f"/sessions/{session_id}/turns", json={"text": "Can I add seats on Pro?", "channel": "chat"})
        self.assertEqual(again.status_code, 202)

    def test_timeout_sends_the_fallback_and_a_trace_error(self) -> None:
        os.environ["ENABLE_FAULTS"] = "1"
        session_id = self.client.post("/sessions").json()["session_id"]
        self.client.post(
            f"/sessions/{session_id}/turns",
            json={"text": "Can I add seats on Pro?", "channel": "chat"},
            headers={"X-Simulate-Failure": "llm_timeout"},
        )
        events = _read(self.client, session_id)
        self.assertIn("temporary problem", _text(events).lower())
        trace = next(data for name, data in events if name == "trace")
        self.assertEqual(trace["error"]["type"], "llm_timeout")
        self.assertGreaterEqual(trace["error"]["retry_count"], 1)
        self.assertEqual(events[-1][0], "done")

    def test_voice_path_uses_the_browser_until_a_tts_model_is_set(self) -> None:
        previous_key = os.environ.get("OPENAI_API_KEY")
        previous_model = os.environ.get("TTS_MODEL")
        os.environ["OPENAI_API_KEY"] = ""
        os.environ["TTS_MODEL"] = ""
        try:
            described = self.client.get("/voice")
            self.assertEqual(described.status_code, 200)
            self.assertEqual(described.json(), {"stt": "browser", "tts": "browser"})
            refused = self.client.post("/tts", json={"text": "Hello from Northstar."})
            self.assertEqual(refused.status_code, 501)
        finally:
            _restore("OPENAI_API_KEY", previous_key)
            _restore("TTS_MODEL", previous_model)

    def test_rate_limit_keeps_the_account_when_the_channel_changes(self) -> None:
        from api.turns import TurnService

        created = self.store.create()
        created["customer_id"] = "cus_ava"
        created["identity_status"] = "verified"
        created["subscription_tier"] = "pro"
        created["channel"] = "chat"
        created["messages"] = [{"role": "user", "content": "What plan am I on?", "channel": "chat", "interrupted": False}]
        self.store.save(created)
        service = TurnService(self.store)
        service.start(created["session_id"], "What plan am I on?", "voice", "rate_limit")
        saved = _wait_for_reply(self.store, created["session_id"])
        self.assertEqual(saved["customer_id"], "cus_ava")
        self.assertEqual(saved["channel"], "mixed")
        self.assertIn("at capacity", saved["messages"][-1]["content"].lower())
        self.assertEqual(saved["messages"][-1]["channel"], "voice")

    def test_interrupt_stops_the_turn(self) -> None:
        entered = threading.Event()

        def factory(fault, cancelled):
            def retrieve(*_args, **_kwargs):
                entered.set()
                while not cancelled():
                    time.sleep(0.01)
                return {"confident": False, "gate": "fail", "reason": "low_confidence", "query": "x", "top_score": 0, "passages": [], "article_title": None}

            return TurnDeps(
                verify_identity=verify_identity,
                get_subscription=get_subscription,
                get_contract=get_contract,
                execute_action=execute_action,
                retrieve=retrieve,
                cancelled=cancelled,
            )

        client = TestClient(create_app(MemorySessionStore(), factory))
        session_id = client.post("/sessions").json()["session_id"]
        client.post(f"/sessions/{session_id}/turns", json={"text": "Can I add seats on Pro?", "channel": "chat"})
        self.assertTrue(entered.wait(2))
        cancelled = client.post(f"/sessions/{session_id}/interrupt")
        self.assertEqual(cancelled.status_code, 202)
        self.assertTrue(cancelled.json()["cancelled"])
        events = _read(client, session_id)
        done = events[-1][1]
        self.assertTrue(done["interrupted"])
        self.assertIn("Stopped there", _text(events))


def _wait_for_reply(store, session_id: str) -> dict:
    deadline = time.time() + 2
    while time.time() < deadline:
        saved = store.get(session_id)
        messages = (saved or {}).get("messages") or []
        if any(message.get("role") == "assistant" for message in messages):
            return saved
        time.sleep(0.02)
    raise AssertionError("the fallback reply was not saved")


def _read(client: TestClient, session_id: str, done_count: int = 1) -> list[tuple[str, dict]]:
    with client.stream("GET", f"/sessions/{session_id}/events") as response:
        status = response.status_code
        buffer = ""
        for chunk in response.iter_text():
            buffer += chunk
            if buffer.count("event: done") >= done_count:
                break
    if status != 200:
        raise AssertionError(status)
    return _parse(buffer)


def _parse(body: str) -> list[tuple[str, dict]]:
    events = []
    for block in body.split("\n\n"):
        name = "message"
        data = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data += line.split(":", 1)[1].strip()
        if data:
            events.append((name, json.loads(data)))
    return events


def _text(events: list[tuple[str, dict]]) -> str:
    return " ".join(data.get("text", "") for name, data in events if name == "token")


def _restore(name: str, previous: str | None) -> None:
    if previous is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = previous


if __name__ == "__main__":
    unittest.main()
