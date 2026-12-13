"""Connection diagnostics without configuration or device identifiers."""

from __future__ import annotations

from math import isfinite
from typing import TYPE_CHECKING, Any

from .const import DOMAIN, SPA
from .version import CLIENT_VERSION

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant


_REASONS = {
    "connect_error", "read_timeout", "read_eof", "read_error", "write_error",
    "write_timeout", "request_timeout", "validation_timeout", "status_timeout",
}
_ERRORS = {
    "OSError", "TimeoutError", "ConnectionError", "ConnectionRefusedError",
    "ConnectionResetError", "ConnectionAbortedError", "BrokenPipeError",
    "gaierror", "herror",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Read process-local connection health; do not contact the spa."""
    result: dict[str, Any] = {
        "client_version": CLIENT_VERSION,
        "status": "not_loaded",
        "connection": None,
    }
    data = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    if "setup_failure" in data:
        raw = data["setup_failure"]
        status = "setup_retry"
    else:
        spa = data.get(SPA)
        getter = getattr(spa, "get_connection_diagnostics", None)
        if not callable(getter):
            return result
        try:
            raw = getter()
        except Exception:
            result["status"] = "unavailable"
            return result
        status = "available"
    if not isinstance(raw, dict):
        result["status"] = "unavailable"
        return result

    # Export only typed health fields. Never include entry data, network
    # addresses, identifiers, raw packets or exception messages.
    connection: dict[str, Any] = {}
    for key in ("tcp_open", "status_connected"):
        value = raw.get(key)
        connection[key] = value if type(value) is bool else None
    for key in ("attempts", "tcp_failures", "status_losses"):
        value = raw.get(key)
        connection[key] = value if type(value) is int and 0 <= value <= 2**53 - 1 else None
    for key in ("outage_seconds", "status_age_seconds"):
        value = raw.get(key)
        connection[key] = (
            value if type(value) in (int, float) and 0 <= value <= 2**53 - 1
            and isfinite(value) else None
        )
    error = raw.get("last_tcp_error_type")
    reason = raw.get("last_disconnect_reason")
    connection["last_tcp_error_type"] = error if isinstance(error, str) and error in _ERRORS else None
    connection["last_disconnect_reason"] = reason if isinstance(reason, str) and reason in _REASONS else None
    result.update(status=status, connection=connection)
    return result
