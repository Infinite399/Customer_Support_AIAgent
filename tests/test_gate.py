"""The gate: score bar, answer check, contradiction, and one rewrite."""

import unittest

from api.rag.gate import compose_query, retrieve_grounded
from api.rag.models import JudgeVerdict, ScoredPassage, UNGROUNDED_REFUSAL
from api.rag.search import tiers_for_filter


def _passage(score: float, text: str = "Adding seats is an Enterprise change.", pid: str = "p1") -> ScoredPassage:
    return ScoredPassage(
        id=pid,
        title="Plan changes",
        heading="Plan changes / Seats",
        text=text,
        source_url="/help/plan-changes",
        score=score,
        tier=("all",),
        area="billing",
    )


class _Index:
    def __init__(self, batches: list[list[ScoredPassage]]) -> None:
        self._batches = list(batches)
        self.calls = 0
        self.tiers: list[tuple[str, ...]] = []

    def search(self, embedding, tiers, top_k):
        self.calls += 1
        self.tiers.append(tuple(tiers))
        return list(self._batches.pop(0))


class _Embedder:
    def embed(self, texts):
        return [[0.1] for _ in texts]


class _Judge:
    def __init__(self, verdicts: list[JudgeVerdict]) -> None:
        self._verdicts = list(verdicts)
        self.calls = 0

    def judge(self, question, passages):
        self.calls += 1
        return self._verdicts.pop(0)


class _Boom:
    def search(self, embedding, tiers, top_k):
        raise ConnectionError("database down")


class GateTests(unittest.TestCase):
    def test_pass_cites_the_article_and_skips_a_rewrite(self) -> None:
        index = _Index([[_passage(0.81), _passage(0.74, "Enterprise can change seats when the contract is active.", "p2")]])
        judge = _Judge([JudgeVerdict(True, False, False)])
        result = retrieve_grounded(
            "Can I add seats on Pro?",
            tier="pro",
            embedder=_Embedder(),
            index=index,
            judge=judge,
        )
        self.assertTrue(result.confident)
        self.assertEqual(result.gate, "pass")
        self.assertIsNone(result.reason)
        self.assertEqual(result.article_title, "Plan changes")
        self.assertEqual(result.attempts, 1)
        self.assertIsNone(result.rewritten_query)
        self.assertEqual(index.calls, 1)
        self.assertEqual(index.tiers, [("pro", "all")])
        self.assertEqual(result.top_score, 0.81)
        self.assertIn("Subscription tier: pro", result.query)

    def test_low_score_rewrites_once_then_passes(self) -> None:
        index = _Index([[_passage(0.40)], [_passage(0.83)]])
        judge = _Judge([JudgeVerdict(True, False, False)])
        result = retrieve_grounded(
            "Can I add seats?",
            tier="pro",
            contract_status="active",
            embedder=_Embedder(),
            index=index,
            judge=judge,
        )
        self.assertTrue(result.confident)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(judge.calls, 1)
        self.assertIsNotNone(result.rewritten_query)
        self.assertIn("tier pro", result.rewritten_query or "")

    def test_second_miss_is_low_confidence(self) -> None:
        index = _Index([[_passage(0.80, "The phone apps show the plan name.")], [_passage(0.79, "The phone apps show the plan name.")]])
        judge = _Judge([JudgeVerdict(False, False, False), JudgeVerdict(False, False, False)])
        result = retrieve_grounded(
            "Do you support Android home screen widgets?",
            embedder=_Embedder(),
            index=index,
            judge=judge,
        )
        self.assertFalse(result.confident)
        self.assertEqual(result.reason, "low_confidence")
        self.assertEqual(result.attempts, 2)
        self.assertEqual(index.calls, 2)
        self.assertIsNone(result.article_title)
        self.assertEqual(result.to_trace()["gate"], "fail")
        self.assertIn("confirmed answer", UNGROUNDED_REFUSAL)

    def test_score_miss_does_not_call_the_judge(self) -> None:
        index = _Index([[_passage(0.2)], [_passage(0.3)]])
        judge = _Judge([])
        result = retrieve_grounded("Something we do not document", embedder=_Embedder(), index=index, judge=judge)
        self.assertEqual(result.reason, "low_confidence")
        self.assertEqual(judge.calls, 0)
        self.assertEqual(result.attempts, 2)

    def test_contradiction_does_not_rewrite(self) -> None:
        index = _Index([[_passage(0.9, "Pro includes seat changes."), _passage(0.88, "Pro does not include seat changes.", "p2")]])
        judge = _Judge([JudgeVerdict(True, True, False)])
        result = retrieve_grounded("Can I add seats on Pro?", tier="pro", embedder=_Embedder(), index=index, judge=judge)
        self.assertEqual(result.reason, "policy_conflict")
        self.assertEqual(index.calls, 1)
        self.assertEqual(result.attempts, 1)

    def test_out_of_scope_does_not_rewrite(self) -> None:
        index = _Index([[_passage(0.8)]])
        judge = _Judge([JudgeVerdict(False, False, True)])
        result = retrieve_grounded("Can you give me medical advice?", embedder=_Embedder(), index=index, judge=judge)
        self.assertEqual(result.reason, "out_of_scope")
        self.assertEqual(index.calls, 1)

    def test_one_passage_cannot_contradict_itself(self) -> None:
        index = _Index([[_passage(0.9)]])
        judge = _Judge([JudgeVerdict(True, True, False)])
        result = retrieve_grounded("Can I add seats on Pro?", tier="pro", embedder=_Embedder(), index=index, judge=judge)
        self.assertTrue(result.confident)

    def test_store_failure_is_tool_unavailable(self) -> None:
        result = retrieve_grounded(
            "Can I add seats on Pro?",
            embedder=_Embedder(),
            index=_Boom(),
            judge=_Judge([]),
        )
        self.assertEqual(result.reason, "tool_unavailable")
        self.assertEqual(result.error, "ConnectionError")
        self.assertEqual(result.passages, ())
        self.assertEqual(result.attempts, 1)

    def test_bar_is_inclusive(self) -> None:
        index = _Index([[_passage(0.72)]])
        judge = _Judge([JudgeVerdict(True, False, False)])
        result = retrieve_grounded(
            "Can I add seats on Pro?",
            score_bar=0.72,
            embedder=_Embedder(),
            index=index,
            judge=judge,
        )
        self.assertTrue(result.confident)

    def test_compose_query_adds_tier_and_contract(self) -> None:
        self.assertEqual(
            compose_query("Resend last month's invoice", "pro", "past_due"),
            "Resend last month's invoice\nSubscription tier: pro\nContract status: past_due",
        )

    def test_tier_filter(self) -> None:
        self.assertEqual(tiers_for_filter(None), ("all",))
        self.assertEqual(tiers_for_filter("enterprise"), ("enterprise", "all"))
        with self.assertRaises(ValueError):
            tiers_for_filter("all")


if __name__ == "__main__":
    unittest.main()
