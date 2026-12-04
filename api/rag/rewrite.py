"""One query rewrite. The customer's words stay. Missing tier or contract status is added.

A feature name this function cannot see stays missing. The turn loop can inject
a model rewriter with the same method when it has one.
"""

from __future__ import annotations


class ContextualRewriter:
    def rewrite(self, question: str, *, tier: str | None, contract_status: str | None) -> str:
        base = question.strip()
        lowered = base.lower()
        extra: list[str] = []
        if tier and tier.lower() not in lowered:
            extra.append(f"tier {tier}")
        if contract_status and contract_status.lower() not in lowered:
            extra.append(f"contract {contract_status}")
        if not extra:
            # The first query already had the entities we know. Ask for the exact rule.
            return f"{base} exact policy for this case"
        return f"{base} {' '.join(extra)}"
