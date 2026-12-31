"""Identities for extra accounts backed by an API key in Keychain."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Tuple


API_KEY_PROVIDERS = frozenset({
    "openrouter", "deepseek", "kimi", "glm", "opendesign", "commandcode",
    "opencode", "devin", "vercel", "fireworks",
})
_SEPARATOR = "@"
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")


def account_identity(provider: str, name: Optional[str] = None) -> Optional[Tuple[str, str, str]]:
    """Return (base provider, name, provider ID and Keychain account), if valid.

    Accept either the configured provider and name or the complete ID. Window
    IDs are split at the first colon by callers, just as for default accounts.
    """
    if name is None:
        provider, _, name = provider.partition(_SEPARATOR)
    if provider not in API_KEY_PROVIDERS or name == "default" or not _NAME_RE.fullmatch(name):
        return None
    return provider, name, provider + _SEPARATOR + name


def base_provider(provider: str) -> str:
    account = account_identity(provider)
    return account[0] if account else provider


@dataclass(frozen=True)
class ApiAccount:
    provider: str
    name: str
    id: str
    enabled: bool = True
