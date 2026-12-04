"""search_knowledge: mock passages for a tier. A search is not permission to answer.

get_tier_docs is the same lookup. The confidence gate lives in api.rag and is separate.
"""

from __future__ import annotations

from api.tools.failures import check

_PASSAGES = (
    {
        "id": "plan-changes-seats",
        "title": "Plan changes",
        "text": "Adding or removing seats is an Enterprise change. Pro does not include seat changes.",
        "source_url": "/help/plan-changes",
        "tier": ("all",),
        "score": 0.91,
        "words": ("seat", "seats", "pro", "enterprise", "plan"),
    },
    {
        "id": "seat-changes",
        "title": "Seat changes",
        "text": "Enterprise admins add or remove seats from the billing page. The contract must be active.",
        "source_url": "/help/seat-changes",
        "tier": ("enterprise",),
        "score": 0.88,
        "words": ("seat", "seats", "enterprise"),
    },
    {
        "id": "invoices",
        "title": "Invoices",
        "text": "An active Pro or Enterprise account can resend an invoice from support.",
        "source_url": "/help/invoices",
        "tier": ("all",),
        "score": 0.84,
        "words": ("invoice", "invoices", "resend", "billing"),
    },
    {
        "id": "password-reset",
        "title": "Password reset",
        "text": "Any verified customer can request a password reset. The reset link expires in one hour.",
        "source_url": "/help/password-reset",
        "tier": ("all",),
        "score": 0.8,
        "words": ("password", "reset"),
    },
    {
        "id": "plan-pro",
        "title": "Pro plan",
        "text": "Pro includes shared inboxes and renews monthly. Seat changes are not included.",
        "source_url": "/help/plans/pro",
        "tier": ("pro",),
        "score": 0.76,
        "words": ("pro", "plan", "renew"),
    },
    {
        "id": "plan-enterprise",
        "title": "Enterprise plan",
        "text": "Enterprise includes seat changes and a named success manager.",
        "source_url": "/help/plans/enterprise",
        "tier": ("enterprise",),
        "score": 0.76,
        "words": ("enterprise", "plan", "seat"),
    },
    {
        "id": "plan-free",
        "title": "Free plan",
        "text": "Free includes one inbox. Paid actions such as invoice resend are not included.",
        "source_url": "/help/plans/free",
        "tier": ("free",),
        "score": 0.7,
        "words": ("free", "plan"),
    },
    {
        "id": "mobile-app",
        "title": "Mobile app",
        "text": "The mobile apps cover inbox and notifications. They do not include widgets.",
        "source_url": "/help/mobile-app",
        "tier": ("all",),
        "score": 0.42,
        "words": ("mobile", "app", "widget", "widgets"),
    },
)


def search_knowledge(query: str, tier: str | None = None, top_k: int = 4, simulate: str | None = None) -> dict:
    """Return up to top_k passages with id, title, text, source_url, and score."""
    forced = check(simulate)
    if forced is not None:
        return {"passages": [], **forced}
    allowed = ("all",) if not tier else (tier, "all")
    words = {word for word in query.lower().split() if len(word) > 2}
    ranked = []
    for passage in _PASSAGES:
        if not set(passage["tier"]) & set(allowed):
            continue
        overlap = len(words & set(passage["words"]))
        score = round(min(passage["score"] + overlap * 0.02, 0.99), 2)
        ranked.append({
            "id": passage["id"],
            "title": passage["title"],
            "text": passage["text"],
            "source_url": passage["source_url"],
            "score": score,
        })
    ranked.sort(key=lambda item: item["score"], reverse=True)
    return {"passages": ranked[:top_k]}


def get_tier_docs(*, query: str, tier: str | None = None, top_k: int = 4, simulate: str | None = None) -> dict:
    """Tier-filtered help-center passages. Same contract as search_knowledge."""
    return search_knowledge(query, tier, top_k, simulate=simulate)
