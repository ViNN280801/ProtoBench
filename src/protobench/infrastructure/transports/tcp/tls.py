"""Compatibility imports for :mod:`protobench_transports.backends.tcp.tls`."""

from protobench_transports.backends.tcp.tls import (
    MINIMUM_VERSION as MINIMUM_VERSION,
    new_client_context as new_client_context,
    new_server_context as new_server_context,
    check_tls_files as check_tls_files,
    client_handshake as client_handshake,
    server_handshake as server_handshake,
    negotiated as negotiated,
    close_tls_quietly as close_tls_quietly,
)
