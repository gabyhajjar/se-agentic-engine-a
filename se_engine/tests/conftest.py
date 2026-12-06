"""Test-wide setup.

The service-to-service ``/internal/*`` routes refuse every call without
``INTERNAL_AUTH_SECRET`` (se_engine.internal_auth), so the tests run with a
fixed, non-secret value.
"""

import os

INTERNAL_SECRET = "test-internal-secret"
os.environ.setdefault("INTERNAL_AUTH_SECRET", INTERNAL_SECRET)
