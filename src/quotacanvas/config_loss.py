"""Find settings and comments that a TOML rewrite would discard."""

from collections import Counter
from typing import Any
import tomllib


def _missing_keys(before: Any, after: Any, prefix: str = "") -> list[str]:
    if isinstance(before, dict):
        result = []
        for key, value in before.items():
            path = f"{prefix}.{key}" if prefix else key
            if not isinstance(after, dict) or key not in after:
                result.append(path)
            else:
                result.extend(_missing_keys(value, after[key], path))
        return result
    if isinstance(before, list) and isinstance(after, list):
        return [key for i, value in enumerate(before) if i < len(after)
                for key in _missing_keys(value, after[i], f"{prefix}[{i}]")]
    return []


def _comments(text: str) -> Counter:
    comments = Counter()
    quote = None
    escaped = False
    i = 0
    while i < len(text):
        char = text[i]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\" and quote in ('"', '"""'):
                escaped = True
            elif text.startswith(quote, i):
                if len(quote) == 3:
                    while i + 3 < len(text) and text[i + 3] == char:
                        i += 1
                i += len(quote) - 1
                quote = None
        elif char in "\"'":
            quote = char * 3 if text.startswith(char * 3, i) else char
            i += len(quote) - 1
        elif char == "#":
            end = text.find("\n", i)
            if end < 0:
                end = len(text)
            comments[text[i:end].rstrip()] += 1
            i = end - 1
        i += 1
    return comments


def detect_config_loss(original: str, rewritten: str) -> dict:
    """Compare with the normalized unedited config, excluding intentional edits."""
    return {"unknown_keys": sorted(set(_missing_keys(tomllib.loads(original), tomllib.loads(rewritten)))),
            "comment_lines": sum((_comments(original) - _comments(rewritten)).values())}


def removed_paths(original: dict, edited: dict, prefix: str = "") -> list[str]:
    result = []
    for key, value in original.items():
        path = f"{prefix}.{key}" if prefix else key
        if key not in edited:
            result.append(path)
        elif isinstance(value, dict) and isinstance(edited[key], dict):
            result.extend(removed_paths(value, edited[key], path))
    return result
