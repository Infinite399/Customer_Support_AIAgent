"""Start the API on every port Railway may route to.

The public domain can target PORT, 8000, or 8080. One Uvicorn server binds the
assigned port. The other two ports forward to it, so a mismatched domain still
reaches the app.
"""

from __future__ import annotations

import os
import socket
import threading


def _port_from_env() -> int:
    raw = os.environ.get("PORT", "").strip()
    if not raw:
        return 8000
    return int(raw)


def _pipe(source: socket.socket, destination: socket.socket) -> None:
    try:
        while True:
            chunk = source.recv(65536)
            if not chunk:
                break
            destination.sendall(chunk)
    except OSError:
        pass


def _bridge(client: socket.socket, target_port: int) -> None:
    try:
        upstream = socket.create_connection(("127.0.0.1", target_port), timeout=5)
    except OSError:
        client.close()
        return
    left = threading.Thread(target=_pipe, args=(client, upstream), daemon=True)
    left.start()
    _pipe(upstream, client)
    client.close()
    upstream.close()


def _forward(listen_port: int, target_port: int) -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", listen_port))
    server.listen(64)
    while True:
        client, _address = server.accept()
        threading.Thread(target=_bridge, args=(client, target_port), daemon=True).start()


def main() -> None:
    primary = _port_from_env()
    extras = [port for port in (8000, 8080) if port != primary]
    print(
        "NORTHSTAR_LISTEN=" + ",".join(f"0.0.0.0:{port}" for port in [primary, *extras]),
        flush=True,
    )
    for port in extras:
        threading.Thread(target=_forward, args=(port, primary), daemon=True).start()

    import uvicorn

    uvicorn.run("api.app:app", host="0.0.0.0", port=primary, proxy_headers=True)


if __name__ == "__main__":
    main()
