import socket

from app.serve import build_dual_stack_sockets


def test_build_dual_stack_sockets_binds_ipv4_and_ipv6() -> None:
    sockets = build_dual_stack_sockets(port=0)
    try:
        families = {sock.family for sock in sockets}
        ports = {sock.getsockname()[1] for sock in sockets}
        assert socket.AF_INET in families
        assert len(ports) == 1
        assert next(iter(ports)) > 0
        if socket.has_ipv6 and socket.AF_INET6 in families:
            assert len(sockets) == 2
    finally:
        for sock in sockets:
            sock.close()
