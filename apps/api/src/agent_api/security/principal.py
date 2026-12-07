from __future__ import annotations

from dataclasses import dataclass

from agent_api.security.rbac import ROLE_PERMISSIONS, Permission, Role


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated caller. Built only from a verified token."""

    user_id: str
    role: Role
    issuer: str
    session_id: str | None = None

    @property
    def permissions(self) -> frozenset[Permission]:
        return ROLE_PERMISSIONS[self.role]

    def has(self, permission: Permission) -> bool:
        return permission in self.permissions
