"""Wire serialization, SigV4 signing, and bounded HTTPS transport."""

from aigp.control_plane.gateway.transport import http as _http
from aigp.control_plane.gateway.transport.http import HttpTransport, _bounded_stream_post

# Compatibility for tests/callers that patch ``aigp.control_plane.gateway.transport.time``.
time = _http.time

__all__ = [
    "HttpTransport",
    "_bounded_stream_post",
]
