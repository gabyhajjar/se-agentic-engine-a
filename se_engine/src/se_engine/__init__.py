"""se_engine — the single installable package of shared SE Engine logic.

One installable package run as multiple process roles off one image. Shared
subpackages (secure_query, authz, audit, tokens, config) and the shared error
family live here exactly once so the validator, authz evaluator, audit writer,
and token logic can never diverge between processes.

See architecture-redesign/02-shared-package.md.
"""

__version__ = "0.1.0"
