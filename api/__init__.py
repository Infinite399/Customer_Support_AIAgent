"""api/: FastAPI agent runtime.

Owns the turn loop, mock tools, retrieval, traces, and barge-in cancellation.
Chat and voice are clients of this process. They do not get a second policy.
"""
