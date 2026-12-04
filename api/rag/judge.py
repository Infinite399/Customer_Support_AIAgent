"""Ask the chat model whether the passages actually answer the question.

A high similarity score is not an answer. This call is the second check in the gate.
Failures raise, and the gate treats that as tool_unavailable rather than a policy claim.
"""

from __future__ import annotations

import json
from typing import Sequence

from api.rag.config import chat_model, llm_timeout_seconds, openai_api_key
from api.rag.models import JudgeVerdict, ScoredPassage

_SYSTEM = """You check retrieved support-policy passages against a customer question.
Return a JSON object with boolean keys answers, contradicts, and out_of_scope.
answers is true only when a passage directly answers the question. A neighboring topic is false.
contradicts is true only when passage 1 and passage 2 state facts that cannot both be true.
out_of_scope is true when the question is outside this product's support policies, account help, and allowed actions.
Use only the passages. Do not use outside knowledge."""


class OpenAIGroundingJudge:
    def __init__(self, client: object, model: str) -> None:
        self._client = client
        self.model = model

    @classmethod
    def from_env(cls) -> "OpenAIGroundingJudge":
        from openai import OpenAI

        client = OpenAI(api_key=openai_api_key(), timeout=llm_timeout_seconds())
        return cls(client, chat_model())

    def judge(self, question: str, passages: Sequence[ScoredPassage]) -> JudgeVerdict:
        response = self._client.chat.completions.create(
            model=self.model,
            temperature=0,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": _SYSTEM},
                {"role": "user", "content": _user_payload(question, passages)},
            ],
        )
        content = response.choices[0].message.content or ""
        try:
            payload = json.loads(content)
        except json.JSONDecodeError as exc:
            raise RuntimeError("grounding judge returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("grounding judge returned invalid JSON")
        return JudgeVerdict(
            answers=bool(payload.get("answers")),
            contradicts=bool(payload.get("contradicts")),
            out_of_scope=bool(payload.get("out_of_scope")),
        )


def _user_payload(question: str, passages: Sequence[ScoredPassage]) -> str:
    blocks = [f"Question:\n{question.strip()}"]
    for index, passage in enumerate(passages, start=1):
        blocks.append(
            f"Passage {index} title: {passage.title}\n"
            f"Passage {index} heading: {passage.heading}\n"
            f"Passage {index} text:\n{passage.text}"
        )
    return "\n\n".join(blocks)
