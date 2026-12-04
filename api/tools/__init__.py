"""Mock tools. Call these directly. The turn loop is a separate caller.

AGENT.md names: verify_identity, get_subscription, get_contract, search_knowledge, execute_action.
verify_user and get_tier_docs are those same lookups.
"""

from api.tools.catalog import execute_action, get_contract, get_subscription, verify_identity
from api.tools.search_knowledge import get_tier_docs, search_knowledge

verify_user = verify_identity

__all__ = [
    "execute_action",
    "get_contract",
    "get_subscription",
    "get_tier_docs",
    "search_knowledge",
    "verify_identity",
    "verify_user",
]
