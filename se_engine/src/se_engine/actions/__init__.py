"""Action registry + handlers. See architecture/04-action-registry.md."""

# Import each action module so its @register_action decorator runs.
from .registry import (
    REGISTRY,
    ActionContext,
    ActionDisabled,
    ActionDispatchError,
    ActionMeta,
    PermissionDenied,
    UnknownAction,
    action_enabled,
    action_setting_key,
    action_verb,
    dispatch,
    register_action,
    render_permission_template,
)

# Side-effect imports register the actions.
from . import aggregate  # noqa: F401
from . import approve_invite_drafts  # noqa: F401
from . import create_case_space  # noqa: F401
from . import create_dashboard  # noqa: F401
from . import daily_brief  # noqa: F401
from . import delete_row  # noqa: F401
from . import describe_table  # noqa: F401
from . import escalate_tac_case  # noqa: F401
from . import get_dashboard  # noqa: F401
from . import insert_row  # noqa: F401
from . import list_dashboards  # noqa: F401
from . import list_tables  # noqa: F401
from . import query_table  # noqa: F401
from . import search_knowledge  # noqa: F401
from . import update_row  # noqa: F401

__all__ = [
    "ActionContext",
    "ActionDisabled",
    "ActionDispatchError",
    "ActionMeta",
    "PermissionDenied",
    "REGISTRY",
    "UnknownAction",
    "action_enabled",
    "action_setting_key",
    "action_verb",
    "dispatch",
    "register_action",
    "render_permission_template",
]
