import socket

from app.serve import build_dual_stack_sockets


def _free_ephemeral_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("0.0.0.0", 0))
        return int(s.getsockname()[1])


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


def test_build_dual_stack_sockets_also_binds_fallback_internal_port_when_port_differs() -> None:
    primary = _free_ephemeral_port()
    fallback = _free_ephemeral_port()
    sockets = build_dual_stack_sockets(port=primary, fallback_internal_port=fallback)
    try:
        bound_ports = {sock.getsockname()[1] for sock in sockets}
        assert primary in bound_ports
        assert fallback in bound_ports
    finally:
        for sock in sockets:
            sock.close()
