"""Exercise the diagnostics hook with a read-only config-entry boundary."""

import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock


COMPONENT = Path(__file__).resolve().parents[1] / "custom_components/spaclient"
package = ModuleType("spa_diagnostics_test")
package.__path__ = [str(COMPONENT)]
sys.modules[package.__name__] = package
spec = importlib.util.spec_from_file_location(
    "spa_diagnostics_test.diagnostics", COMPONENT / "diagnostics.py"
)
diagnostics = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = diagnostics
spec.loader.exec_module(diagnostics)


class DiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.entry = SimpleNamespace(
            entry_id="example-entry",
            data={"host": "198.51.100.7", "name": "Private device", "password": "example-secret"},
        )

    def hass(self, provider):
        return SimpleNamespace(data={"spaclient": {"example-entry": {"spa": provider}}})

    async def test_only_typed_connection_health_is_exported(self):
        raw = {
            "tcp_open": True, "status_connected": True,
            "attempts": 4, "tcp_failures": 1, "status_losses": 2,
            "outage_seconds": None, "status_age_seconds": 0.4,
            "last_tcp_error_type": "ConnectionRefusedError",
            "last_disconnect_reason": "read_eof",
            "host": "198.51.100.7", "mac": "00:00:00:00:00:01",
            "packet": "private payload", "client_version": "untrusted version",
        }
        provider = SimpleNamespace(get_connection_diagnostics=Mock(return_value=raw))
        result = await diagnostics.async_get_config_entry_diagnostics(self.hass(provider), self.entry)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["connection"], {key: raw[key] for key in (
            "tcp_open", "status_connected", "attempts", "tcp_failures", "status_losses",
            "outage_seconds", "status_age_seconds", "last_tcp_error_type", "last_disconnect_reason",
        )})
        self.assertEqual(result["client_version"], diagnostics.CLIENT_VERSION)
        provider.get_connection_diagnostics.assert_called_once_with()
        encoded = json.dumps(result, allow_nan=False)
        for secret in ("198.51.100.7", "Private device", "example-secret", "00:00:00:00:00:01", "private payload", "untrusted version"):
            self.assertNotIn(secret, encoded)

    async def test_unknown_or_invalid_values_are_not_exported(self):
        raw = {
            "tcp_open": "yes", "status_connected": 1,
            "attempts": True, "tcp_failures": -1, "status_losses": 0.5,
            "outage_seconds": float("nan"), "status_age_seconds": float("inf"),
            "last_tcp_error_type": "error at 198.51.100.7",
            "last_disconnect_reason": ["read_eof"],
        }
        result = await diagnostics.async_get_config_entry_diagnostics(
            self.hass(SimpleNamespace(get_connection_diagnostics=lambda: raw)), self.entry
        )
        self.assertTrue(all(value is None for value in result["connection"].values()))
        json.dumps(result, allow_nan=False)

    async def test_unloaded_entry_is_reported_without_config(self):
        result = await diagnostics.async_get_config_entry_diagnostics(SimpleNamespace(data={}), self.entry)
        self.assertEqual(result, {"client_version": diagnostics.CLIENT_VERSION, "status": "not_loaded", "connection": None})

    async def test_failed_setup_exports_only_the_captured_health(self):
        failure = {
            "tcp_open": False, "status_connected": False,
            "attempts": 1, "tcp_failures": 1, "status_losses": 0,
            "outage_seconds": 0.2, "status_age_seconds": None,
            "last_tcp_error_type": "ConnectionRefusedError",
            "last_disconnect_reason": "connect_error",
            "host": "198.51.100.7", "error": "private network details",
        }
        hass = SimpleNamespace(data={"spaclient": {"example-entry": {"setup_failure": failure}}})
        result = await diagnostics.async_get_config_entry_diagnostics(hass, self.entry)
        self.assertEqual(result["status"], "setup_retry")
        self.assertEqual(result["connection"]["last_tcp_error_type"], "ConnectionRefusedError")
        self.assertEqual(result["connection"]["outage_seconds"], 0.2)
        self.assertNotIn("198.51.100.7", json.dumps(result))
        self.assertNotIn("private", json.dumps(result))

    async def test_invalid_failure_snapshot_is_unavailable(self):
        hass = SimpleNamespace(data={"spaclient": {"example-entry": {"setup_failure": "private"}}})
        result = await diagnostics.async_get_config_entry_diagnostics(hass, self.entry)
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["connection"])

    async def test_failed_getter_does_not_export_exception(self):
        getter = Mock(side_effect=RuntimeError("private network address"))
        result = await diagnostics.async_get_config_entry_diagnostics(
            self.hass(SimpleNamespace(get_connection_diagnostics=getter)), self.entry
        )
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["connection"])
        self.assertNotIn("private", json.dumps(result))

    def test_manifest_identifies_the_loaded_runtime(self):
        manifest = json.loads((COMPONENT / "manifest.json").read_text())
        self.assertEqual(manifest["version"], diagnostics.CLIENT_VERSION)


if __name__ == "__main__":
    unittest.main()
