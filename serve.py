"""Start the API on the port Railway assigned.

Railway proxies to the PORT environment variable. A hardcoded 8000 does not
receive public traffic unless the domain target is changed to that same number.
"""

from __future__ import annotations

import os


def main() -> None:
    raw = os.environ.get("PORT", "").strip()
    port = int(raw) if raw else 8000
    print(f"NORTHSTAR_LISTEN=0.0.0.0:{port}", flush=True)
    import uvicorn

    uvicorn.run("api.app:app", host="0.0.0.0", port=port, proxy_headers=True)


if __name__ == "__main__":
    main()
