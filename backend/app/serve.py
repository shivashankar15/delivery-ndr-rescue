import os
import socket

import uvicorn

from app.core.logging import get_logger

logger = get_logger(__name__)


def _bind_port_sockets(port: int, backlog: int = 2048) -> list[socket.socket]:
    """Bind IPv4 (0.0.0.0) and IPv6 (::) sockets for a single port."""
    sockets: list[socket.socket] = []

    sock4 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock4.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock4.bind(("0.0.0.0", port))
    sock4.listen(backlog)
    sock4.setblocking(False)
    sockets.append(sock4)
    bound_port = int(sock4.getsockname()[1])

    try:
        sock6 = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        sock6.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock6.bind(("::", bound_port))
        sock6.listen(backlog)
        sock6.setblocking(False)
        sockets.append(sock6)
    except OSError as exc:
        logger.warning(
            "IPv6 socket bind skipped; running IPv4 listener only",
            extra={"extra_fields": {"port": bound_port, "error_type": type(exc).__name__}},
        )

    return sockets


def build_dual_stack_sockets(
    port: int, backlog: int = 2048, *, fallback_internal_port: int | None = 8000
) -> list[socket.socket]:
    """
    Bind explicit IPv4 (0.0.0.0) and IPv6 (::) listening sockets on ``port``.
    If Railway assigns a dynamic ``PORT`` different from ``fallback_internal_port``
    (default 8000), also bind dual-stack listeners on 8000 when available so
    ``*.railway.internal:8000`` connections succeed alongside ``$PORT``.
    """
    sockets = _bind_port_sockets(port, backlog=backlog)
    actual_port = int(sockets[0].getsockname()[1])

    if fallback_internal_port is not None and actual_port != fallback_internal_port and port != 0:
        try:
            sockets.extend(_bind_port_sockets(fallback_internal_port, backlog=backlog))
        except OSError as exc:
            logger.warning(
                "Could not bind fallback internal port alongside PORT",
                extra={
                    "extra_fields": {
                        "port": actual_port,
                        "fallback_port": fallback_internal_port,
                        "error_type": type(exc).__name__,
                    }
                },
            )

    return sockets


def main() -> None:
    raw_port = os.environ.get("PORT")
    port = int(raw_port or "8000")
    log_level = os.environ.get("LOG_LEVEL", "info").lower()
    sockets = build_dual_stack_sockets(port)
    bindings = [f"{sock.getsockname()[0]}:{sock.getsockname()[1]}" for sock in sockets]
    logger.info(
        "Starting dual-stack FastAPI server via app.serve",
        extra={
            "extra_fields": {
                "env_port": raw_port,
                "port": port,
                "bound_sockets": bindings,
            }
        },
    )
    print(f"app.serve listening on {bindings} (PORT={raw_port or 'default:8000'})", flush=True)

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
