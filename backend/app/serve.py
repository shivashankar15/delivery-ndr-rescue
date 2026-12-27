import os
import socket

import uvicorn

from app.core.logging import get_logger

logger = get_logger(__name__)


def build_dual_stack_sockets(port: int, backlog: int = 2048) -> list[socket.socket]:
    """
    Bind explicit IPv4 (0.0.0.0) and IPv6 (::) listening sockets on ``port``.
    Ensures FastAPI/Uvicorn accepts Railway IPv6-only *.railway.internal traffic
    as well as Docker Compose / localhost IPv4 traffic simultaneously.
    """
    sockets: list[socket.socket] = []

    sock4 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock4.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock4.bind(("0.0.0.0", port))
    sock4.listen(backlog)
    sockets.append(sock4)
    bound_port = int(sock4.getsockname()[1])

    try:
        sock6 = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        sock6.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock6.bind(("::", bound_port))
        sock6.listen(backlog)
        sockets.append(sock6)
    except OSError as exc:
        logger.warning(
            "IPv6 socket bind skipped; running IPv4 listener only",
            extra={"extra_fields": {"port": bound_port, "error_type": type(exc).__name__}},
        )

    return sockets


def main() -> None:
    port = int(os.environ.get("PORT", "8000"))
    log_level = os.environ.get("LOG_LEVEL", "info").lower()
    sockets = build_dual_stack_sockets(port)
    config = uvicorn.Config(
        "app.main:app",
        host="0.0.0.0",
        port=port,
        log_level=log_level,
    )
    server = uvicorn.Server(config)
    try:
        server.run(sockets=sockets)
    finally:
        for sock in sockets:
            try:
                sock.close()
            except OSError:
                pass


if __name__ == "__main__":
    main()
