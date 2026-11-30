"""se_engine.adapter — the ``bot-adapter`` process role.

The Webex recv loop (parse a message → ``XADD queue:incoming`` → ACK, non-blocking)
and the send loop (consume ``queue:outgoing`` → Webex REST ``POST /v1/messages``)
folded verbatim from the standalone ``bot-adapter`` service (P2 final fold). Run it
with ``python -m se_engine.adapter`` off the shared ``se_engine`` image — the last
app role to become a ``se_engine`` entrypoint (the one-image keystone).

Only this subpackage talks to Webex (the sole Webex-SDK / Webex-REST caller, per the
stack conventions). Audit goes through ``se_engine.audit``; its settings stay
adapter-local (:class:`se_engine.adapter.config.Settings`) because the recv/send env
(``WEBEX_*``, ``SEND_*``, ``RECONNECT_*``, ``SEEN_*``) differs from ``se_engine.config``.
"""

__version__ = "0.1.0"
