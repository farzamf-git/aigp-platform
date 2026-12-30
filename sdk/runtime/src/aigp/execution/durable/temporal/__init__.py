"""Temporal attachment contracts plus the backend exports adopters import from this root.

The ``codec``, ``connection``, ``client`` and ``worker`` submodules are deprecated for 2.0.0.
"""

from aigp.execution.durable.backends.temporal.connection import (
    connect_kwargs,
    tracing_interceptors,
)
from aigp.execution.durable.backends.temporal.security import (
    EncryptionCodec,
    data_converter,
    encryption_codec,
    resolve_aes_key,
    rpc_metadata,
    tls_config,
)

__all__ = [
    "EncryptionCodec",
    "connect_kwargs",
    "data_converter",
    "encryption_codec",
    "resolve_aes_key",
    "rpc_metadata",
    "tls_config",
    "tracing_interceptors",
]
