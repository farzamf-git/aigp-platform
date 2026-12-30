"""Compatibility alias for the OpenSearch Serverless semantic backend."""

import sys

from aigp.execution.cache.backends.opensearch import backend as _implementation

sys.modules[__name__] = _implementation
