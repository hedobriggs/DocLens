"""Who owns a request: every document, vector and query is scoped to one user.

The frontend signs users in and forwards their stable user ID in the
X-DocLens-User header, next to the shared internal key. The backend never
trusts a user ID without that key, and every read or write is filtered by it.
"""
import re
from typing import Optional

from fastapi import Header, HTTPException

USER_HEADER = 'X-DocLens-User'
OWNER_KEY = 'owner_id'
_USER_ID = re.compile(r'^[A-Za-z0-9._:@-]{1,128}$')


def valid_user_id(value) -> Optional[str]:
    """Return the user ID if it is well formed, otherwise None."""
    if isinstance(value, bytes):
        try:
            value = value.decode('ascii')
        except UnicodeDecodeError:
            return None
    if isinstance(value, str) and _USER_ID.fullmatch(value):
        return value
    return None


def require_user(x_doclens_user: Optional[str] = Header(default=None)) -> str:
    """FastAPI dependency: the signed-in user's ID, or 400 when missing."""
    owner = valid_user_id(x_doclens_user)
    if owner is None:
        raise HTTPException(status_code=400, detail='A signed-in user is required.')
    return owner
