"""Roles and permissions.

The role comes from a verified token claim, never from a request body. Roles are ordered: each
role has every permission of the roles below it, which is what "minimum role" means in the
tool policy table (docs/PLAN.md section 5).
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    VIEWER = "viewer"
    AGENT = "agent"
    APPROVER = "approver"
    ADMIN = "admin"

    @property
    def rank(self) -> int:
        return _RANK[self]

    def at_least(self, other: Role) -> bool:
        return self.rank >= other.rank


_RANK = {Role.VIEWER: 0, Role.AGENT: 1, Role.APPROVER: 2, Role.ADMIN: 3}


class Permission(StrEnum):
    RUNS_CREATE = "runs:create"
    RUNS_READ = "runs:read"
    KB_READ = "kb:read"
    CUSTOMERS_READ = "customers:read"
    ACTIONS_REQUEST = "actions:request"
    APPROVALS_READ = "approvals:read"
    APPROVALS_DECIDE = "approvals:decide"
    AUDIT_READ = "audit:read"
    BUDGETS_MANAGE = "budgets:manage"


_OWN: dict[Role, frozenset[Permission]] = {
    Role.VIEWER: frozenset({Permission.RUNS_CREATE, Permission.RUNS_READ, Permission.KB_READ}),
    Role.AGENT: frozenset({Permission.CUSTOMERS_READ, Permission.ACTIONS_REQUEST}),
    Role.APPROVER: frozenset({Permission.APPROVALS_READ, Permission.APPROVALS_DECIDE}),
    Role.ADMIN: frozenset({Permission.AUDIT_READ, Permission.BUDGETS_MANAGE}),
}


def permissions_for(role: Role) -> frozenset[Permission]:
    granted: set[Permission] = set()
    for candidate in Role:
        if role.at_least(candidate):
            granted |= _OWN[candidate]
    return frozenset(granted)


ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {role: permissions_for(role) for role in Role}


def parse_role(value: object) -> Role | None:
    """Map a claim value to a Role. Anything unknown is None, which callers must deny."""
    if isinstance(value, str):
        try:
            return Role(value.strip().lower())
        except ValueError:
            return None
    return None
