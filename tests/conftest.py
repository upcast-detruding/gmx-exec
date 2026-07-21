"""Offline by construction. A test not marked `live` or `fork` that
opens a socket fails — network access makes a test flaky and non-reproducible, and the
whole suite is meant to run from recorded fixtures.
"""

import socket

import pytest


@pytest.fixture(autouse=True)
def _no_network(request):
    if request.node.get_closest_marker("live") or request.node.get_closest_marker("fork"):
        yield
        return
    real = socket.socket

    def blocked(*args, **kwargs):
        raise RuntimeError("offline test opened a socket; mark it `live`/`fork` or use a fixture")

    socket.socket = blocked
    try:
        yield
    finally:
        socket.socket = real
