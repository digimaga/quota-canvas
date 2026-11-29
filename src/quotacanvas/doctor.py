"""Read-only diagnostics from saved fetch results and local credential checks."""

from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import gate, providers
from .config import Config
from .i18n import t
from .providers._base import public_error


_DETECTION_SOURCES = {
    "providers.detect.claude": "keychain",
    "providers.detect.codex": "cli_login",
    "providers.detect.grok": "cli_login",
    "providers.detect.gemini": "agy_cli",
    "providers.detect.glm_keychain": "keychain",
    "providers.detect.glm_env": "environment",
    "providers.detect.opencode_auth": "cli_login",
    "providers.detect.devin_cli": "cli_login",
    "providers.detect.devin_desktop": "desktop_login",
    "providers.detect.commandcode_auth": "cli_login",
    "providers.muse.source_app": "app_cache",
}

_FAILURE_HINTS = {
    "relogin": "check credentials or sign in again",
    "unconfigured": "set credentials or sign in",
    "transient": "temporary failure",
    "parse": "unexpected response format",
    "permanent": "check provider configuration",
}


def _template_value(value: str, template: str) -> Optional[str]:
    """Extract one substitution from a detection description without publishing it."""
    before, _, after = template.partition("<value>")
    if value.startswith(before) and value.endswith(after):
        return value[len(before):len(value) - len(after)]
    return None


def _detection_source(source: Optional[str], provider: providers.Provider) -> str:
    """Report a source category, omitting paths and environment variable names."""
    if not isinstance(source, str):
        return "unknown"
    if source == "Codex app-server":
        return "codex_app_server"
    for template in (t("providers.detect.api_key", name=provider.name, source="<value>"),
                     t("providers.detect.api_key", name=provider.shown_name, source="<value>"),
                     t("providers.detect.glm", source="<value>")):
        inner = _template_value(source, template)
        if inner is not None:
            source = inner
            break
    for key, category in _DETECTION_SOURCES.items():
        if source == t(key):
            return category
    for key, field, category in (
        ("keychain", "provider", "keychain"), ("env", "variable", "environment"),
        ("opendesign_config", "path", "cli_login"),
    ):
        template = t("providers.detect." + key, **{field: "<value>"})
        if _template_value(source, template) is not None:
            return category
    return "unknown"


def _read_last_good(path: Path) -> dict:
    """Read metadata only, without logging malformed account data or paths."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _saved_fetches(status: dict) -> dict:
    """Read provider results, reconstructing what we can from older status files."""
    latest = {}
    for field in ("cards", "balances", "windows", "errors"):
        entries = status.get(field)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("provider"), str):
                continue
            saved = latest.setdefault(entry["provider"], {})
            for key in ("fetched_at", "error", "stale_error"):
                if entry.get(key):
                    saved[key] = entry[key]
    stored = status.get("provider_fetches")
    if isinstance(stored, dict):
        latest.update({pid: entry for pid, entry in stored.items() if isinstance(entry, dict)})
    return latest


def _timestamp(value, now: datetime) -> tuple[Optional[str], Optional[float]]:
    try:
        at = gate.parse_dt(value)
        age = (now - at).total_seconds() if at is not None else None
    except (OSError, ValueError, OverflowError):
        return None, None
    if at is None or age is None or age < -gate.STALE_FUTURE_TOLERANCE_SECONDS:
        return None, None
    return at.isoformat(), max(0.0, age)


def _retry_after(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if value >= 0 and math.isfinite(value) else None
    except OverflowError:
        return None


def _fetch_details(saved: Optional[dict], good, until: Optional[datetime], now: datetime) -> dict:
    good = good if isinstance(good, dict) and not good.get("error") else None
    fetch_state = "unknown" if saved is None else "ok"
    entry = saved or {}
    error, error_kind = public_error(entry.get("error"), entry.get("error_kind"))
    stale, stale_kind = public_error(entry.get("stale_error"), entry.get("error_kind"))
    if saved is None and until is not None:
        error, error_kind = "HTTP 429", "transient"
    if error:
        fetch_state = "error"
    elif stale:
        fetch_state = "stale"
    good_at, good_age = _timestamp((good or {}).get("fetched_at"), now)
    fetched_at, fetched_age = _timestamp(entry.get("fetched_at"), now)
    attempt = entry.get("last_attempt_at", None if stale else entry.get("fetched_at"))
    attempt_at, attempt_age = _timestamp(attempt, now)
    return {
        "fetch_state": fetch_state,
        "error": error,
        "stale_error": stale,
        "error_kind": error_kind or stale_kind,
        "retry_after": _retry_after(entry.get("retry_after")),
        "retry_at": until.isoformat() if until is not None else None,
        "backoff_seconds": (until - now).total_seconds() if until is not None else None,
        "using_last_good": None if saved is None else fetch_state == "stale",
        "last_good_available": good is not None,
        "last_good_fetched_at": good_at,
        "last_good_age_seconds": good_age,
        "fetched_at": fetched_at,
        "age_seconds": fetched_age,
        "last_attempt_at": attempt_at,
        "last_attempt_age_seconds": attempt_age,
    }


def build_report(cfg: Config, status_path: Path, last_good_path: Path,
                 backoff: dict[str, datetime], now: datetime) -> dict:
    state, status, reason = gate.load_status(status_path, cfg.routing.stale_minutes, now)
    status = status or {}
    updated_at, age = _timestamp(status.get("updated_at"), now)
    latest = _saved_fetches(status)
    good = _read_last_good(last_good_path)
    enabled = cfg.providers.enabled()
    entries = []
    for pid, provider in providers.REGISTRY.items():
        detection = providers._detection(provider)
        source = _detection_source(detection.source, provider) if detection.detected else None
        detection_error, _ = public_error(detection.error)
        # These checks only find the executable or saved cache. Login is unverified.
        credentials = (None if pid in {"gemini", "muse"} or source == "codex_app_server"
                       else detection.detected)
        entries.append({"provider": pid, "enabled": pid in enabled, "detected": detection.detected,
                        "credentials_detected": credentials, "source": source,
                        "detection_error": detection_error,
                        **_fetch_details(latest.get(pid), good.get(pid), backoff.get(pid), now)})
    # Custom server names and labels can be hostnames or other private identifiers.
    for number, (name, local) in enumerate(cfg.providers.local.items(), start=1):
        pid = "local:" + name
        key, source, key_error = providers.local.locate_local_key_with_status(
            name, local.api_key_env)
        # The server may accept anonymous requests when no key is configured.
        credentials = bool(key) if key_error is None and (key or local.api_key_env) else None
        detection_error, _ = public_error(str(key_error)) if key_error else (None, None)
        entries.append({"provider": f"local:{number}", "enabled": local.enabled,
                        "detected": bool(key), "credentials_detected": credentials,
                        "source": source, "detection_error": detection_error,
                        **_fetch_details(latest.get(pid), good.get(pid), backoff.get(pid), now)})
    return {"status": {"updated_at": updated_at, "age_seconds": age, "stale": state == "stale",
                       "reason": reason or None, "paused": status.get("paused") is True},
            "providers": entries}


def format_report(report: dict) -> str:
    def age(seconds: Optional[float]) -> str:
        if seconds is None:
            return "unknown"
        for unit, duration in (("d", 86400), ("h", 3600), ("min", 60)):
            if seconds >= duration:
                return f"{seconds / duration:.1f}{unit}"
        return f"{seconds:.0f}s"

    status = report["status"]
    lines = [f"Saved status: {status['reason'] or 'current'} (age {age(status['age_seconds'])})"]
    if status["paused"]:
        lines.append("Display is paused")
    for entry in report["providers"]:
        enabled = "enabled" if entry["enabled"] else "disabled"
        credentials = {True: "found", False: "missing", None: "unverified"}
        auth = credentials[entry["credentials_detected"]]
        source = f" ({entry['source']})" if entry["source"] else ""
        lines.append(f"{entry['provider']:12} {enabled}, credentials {auth}{source}, "
                     f"last fetch {entry['fetch_state']} (age {age(entry['last_attempt_age_seconds'])})")
        reason = entry["error"] or entry["stale_error"]
        if reason:
            kind = entry["error_kind"] or "unclassified"
            hint = _FAILURE_HINTS.get(kind)
            label = f"{kind} ({hint})" if hint else kind
            lines.append(f"  {label}: {reason}")
        if entry["detection_error"]:
            lines.append(f"  Credential check: {entry['detection_error']}")
        if entry["using_last_good"] or entry["last_good_available"]:
            state = "in use" if entry["using_last_good"] else "saved"
            seconds = entry["age_seconds"] if entry["using_last_good"] else entry["last_good_age_seconds"]
            lines.append(f"  Last good {state} (age {age(seconds)})")
        if entry["retry_after"] is not None:
            lines.append(f"  Server Retry-After: {age(entry['retry_after'])}")
        if entry["backoff_seconds"] is not None:
            lines.append(f"  429 backoff: {age(entry['backoff_seconds'])} remaining")
    return "\n".join(lines)
