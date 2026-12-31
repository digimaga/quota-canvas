"""Private fingerprints used to match fetched usage with its last-good entry."""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator, Optional


_SCOPE_FORMAT = re.compile(r"sha256:[0-9a-f]{64}")
_capture: ContextVar[Optional[dict[str, str]]] = ContextVar("account_scope", default=None)


def account_scope(provider: str, identity: object, *context: str) -> Optional[str]:
    if not isinstance(identity, str) or not identity:
        return None
    value = json.dumps([provider, identity, *context]).encode()
    return "sha256:" + hashlib.sha256(value).hexdigest()


def valid_account_scope(scope: object) -> bool:
    return isinstance(scope, str) and _SCOPE_FORMAT.fullmatch(scope) is not None


@contextmanager
def capture_account_scope(*, propagate: bool = False) -> Iterator[dict[str, str]]:
    """Collect fingerprints, optionally passing them to the enclosing fetch."""
    scopes: dict[str, str] = {}
    token = _capture.set(scopes)
    try:
        yield scopes
    finally:
        _capture.reset(token)
        parent = _capture.get()
        if propagate and parent is not None:
            parent.update(scopes)


def note_account_scope(provider: str, identity: object, *context: str) -> None:
    scopes = _capture.get()
    if scopes is not None:
        scope = account_scope(provider, identity, *context)
        if scope is not None:
            scopes[provider] = scope
