"""Bind filesystem paths to the authenticated account, including pipeline threads."""

import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

OWNER_ENV = "DUBSCRIPT_JOB_OWNER"
_owner = ContextVar("workspace_owner", default=os.environ.get(OWNER_ENV))


def owner():
    return _owner.get()


def is_owner(value):
    try:
        return str(UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


@contextmanager
def for_owner(user_id):
    if not is_owner(user_id):
        raise ValueError("Invalid workspace owner")
    token = _owner.set(user_id)
    try:
        yield
    finally:
        _owner.reset(token)


def root(base):
    user_id = owner()
    if user_id is None:  # Existing standalone CLI workspaces
        return base
    if not is_owner(user_id):
        raise ValueError("Invalid workspace owner")
    return base / user_id


class InvalidSlug(ValueError):
    pass


def show_dir(base, slug):
    if not re.fullmatch(r"[\w-]+", slug, re.ASCII):
        raise InvalidSlug("올바른 작품 이름을 입력해 주세요.")
    return root(base) / slug
