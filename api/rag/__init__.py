"""rag/: chunking, embeddings, pgvector, and the confidence gate.

The turn loop calls retrieve_grounded. That searches, applies the gate, rewrites
the query once when the miss can be retried, and returns passages, scores, and
the confident flag. search_knowledge is the single lookup under that call.
"""

from api.rag.gate import retrieve_grounded
from api.rag.models import UNGROUNDED_REFUSAL, GroundingResult, ScoredPassage

__all__ = [
    "GroundingResult",
    "ScoredPassage",
    "UNGROUNDED_REFUSAL",
    "retrieve_grounded",
]
