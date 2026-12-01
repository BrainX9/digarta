"""Object-level authorisation helpers.

There is deliberately no admin bypass: admins do not see other users' documents.
"""

import uuid

from digarta.auth.principal import Principal


class ObjectNotFoundError(LookupError):
    """Raised for objects that do not exist *or* belong to someone else (no existence leak)."""


def ensure_owner(principal: Principal, owner_id: uuid.UUID) -> None:
    if principal.user_id != owner_id:
        raise ObjectNotFoundError
