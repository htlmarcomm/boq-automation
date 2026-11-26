"""Roles and what each may do. The single place to change access rules.

Endpoints ask for a permission, never a role, so a new role (or a change to one) is a change
here only. The mapping can also be overridden without a code change through
ROLE_PERMISSIONS_JSON in backend/.env, e.g. {"boq_user": ["boq:view", "mapping:edit"]}.
"""
import json
import logging
from functools import lru_cache

from app.core.config import get_settings

log = logging.getLogger(__name__)

# Every permission the application checks, with what it allows.
PERMISSIONS: dict[str, str] = {
    "users:manage": "Create, edit, deactivate users and change their roles",
    "settings:manage": "View and manage system settings",
    "projects:view_all": "Open every BOQ project, not only own or assigned ones",
    "projects:assign": "Assign people to BOQ projects they can open",
    "projects:manage": "Rename and archive BOQ projects they can open (creators can always do this)",
    "boq:upload": "Upload BOQ workbooks and confirm their columns",
    "mapping:run": "Run component mapping on a BOQ",
    "mapping:edit": "Review and edit component mappings (add, replace, remove, flag)",
    "mapping:approve": "Approve mappings and confirm Cost Sheet Type corrections",
    "export:run": "Export mapped BOQs and download the results",
    "item_master:view": "Search the Item Master",
    "item_master:manage": "Upload a new Item Master",
    "knowledge:view": "Browse historical BOQ knowledge (admin only; matching uses it for every user regardless)",
    "knowledge:manage": "Add, replace, reprocess and delete historical BOQs; scan folders",
}

ROLES: dict[str, dict] = {
    "admin": {"label": "Admin", "permissions": sorted(PERMISSIONS)},
    "boq_manager": {"label": "BOQ Manager", "permissions": [
        "projects:assign", "projects:manage", "boq:upload", "mapping:run", "mapping:edit", "mapping:approve", "export:run",
        "item_master:view",
    ]},
    "boq_user": {"label": "BOQ User", "permissions": [
        "boq:upload", "mapping:run", "mapping:edit", "export:run", "item_master:view",
    ]},
}

DEFAULT_ROLE = "boq_user"


@lru_cache
def role_permissions() -> dict[str, frozenset[str]]:
    table = {role: frozenset(spec["permissions"]) for role, spec in ROLES.items()}
    raw = get_settings().role_permissions_json.strip()
    if raw:
        try:
            override = json.loads(raw)
            for role, perms in override.items():
                unknown = set(perms) - set(PERMISSIONS)
                if unknown:
                    log.warning("ROLE_PERMISSIONS_JSON: ignoring unknown permissions %s", sorted(unknown))
                if role in table:
                    table[role] = frozenset(p for p in perms if p in PERMISSIONS)
                else:
                    log.warning("ROLE_PERMISSIONS_JSON: ignoring unknown role %r", role)
        except (ValueError, AttributeError) as e:
            log.error("ROLE_PERMISSIONS_JSON is not valid JSON ({role: [permissions]}); using defaults: %s", e)
    return table


def permissions_for(role: str) -> frozenset[str]:
    """Unknown roles (such as the pre-authentication "engineer") get nothing."""
    return role_permissions().get(role, frozenset())


def has_permission(role: str, permission: str) -> bool:
    return permission in permissions_for(role)


def role_label(role: str) -> str:
    return ROLES.get(role, {}).get("label", role)
