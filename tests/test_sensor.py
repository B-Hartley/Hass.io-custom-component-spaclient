"""Runtime identity stays readable when the loaded spa loses its connection."""

import ast
from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


COMPONENT = Path(__file__).resolve().parents[1] / "custom_components/spaclient"


class Entity:
    """Home Assistant's default availability and polling behavior."""

    @property
    def available(self):
        return getattr(self, "_attr_available", True)

    @property
    def should_poll(self):
        return self._attr_should_poll


class SensorEntity(Entity):
    pass


def load_sensor():
    """Execute the actual entity classes with narrow Home Assistant stand-ins."""
    namespace = runpy.run_path(str(COMPONENT / "const.py"))
    namespace.update(runpy.run_path(str(COMPONENT / "version.py")))
    namespace.update(
        Entity=Entity, SensorEntity=SensorEntity, CONF_NAME="name",
        EntityCategory=SimpleNamespace(DIAGNOSTIC="diagnostic"),
    )
    for filename, names in (
        ("__init__.py", {"SpaClientDevice"}),
        ("sensor.py", {"SpaClientVersion", "SpaFaultLog", "async_setup_entry"}),
    ):
        path = COMPONENT / filename
        tree = ast.parse(path.read_text(), filename=str(path))
        selected = [node for node in tree.body if getattr(node, "name", None) in names]
        if {node.name for node in selected} != names:
            raise AssertionError("A sensor or its base class was removed or renamed")
        exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


class RuntimeVersionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sensor = load_sensor()
        self.connected = True
        self.spa = SimpleNamespace(
            get_macaddr=lambda: "00:00:00:00:00:01",
            get_gateway_status=lambda: self.connected,
            get_ssid=lambda: "Balboa firmware version",
        )
        self.entry = SimpleNamespace(entry_id="example-entry", data={"name": "Hot Tub"})

    def test_runtime_version_remains_available_when_gateway_disconnects(self):
        version = self.sensor["SpaClientVersion"](self.spa, self.entry)
        fault = self.sensor["SpaFaultLog"](self.spa, self.entry)
        self.assertTrue(fault.available)
        self.connected = False
        self.assertFalse(fault.available)
        self.assertTrue(version.available)
        self.assertFalse(version.should_poll)
        self.assertEqual(version.native_value, self.sensor["CLIENT_VERSION"])
        self.assertNotEqual(version.native_value, self.spa.get_ssid())
        self.assertEqual(version._attr_entity_category, "diagnostic")

    def test_unique_id_distinguishes_spas_and_existing_fault_sensor(self):
        first = self.sensor["SpaClientVersion"](self.spa, self.entry)
        second_spa = SimpleNamespace(get_macaddr=lambda: "00:00:00:00:00:02")
        second = self.sensor["SpaClientVersion"](second_spa, self.entry)
        fault = self.sensor["SpaFaultLog"](self.spa, self.entry)
        self.assertEqual(first.unique_id, "000000000001#client_version")
        self.assertNotEqual(first.unique_id, second.unique_id)
        self.assertNotEqual(first.unique_id, fault.unique_id)

    async def test_setup_adds_runtime_version_alongside_fault_sensor(self):
        hass = SimpleNamespace(data={"spaclient": {self.entry.entry_id: {"spa": self.spa}}})
        add_entities = Mock()
        await self.sensor["async_setup_entry"](hass, self.entry, add_entities)
        entities, update_before_add = add_entities.call_args.args
        self.assertTrue(update_before_add)
        self.assertEqual([type(entity) for entity in entities], [
            self.sensor["SpaFaultLog"], self.sensor["SpaClientVersion"],
        ])


if __name__ == "__main__":
    unittest.main()
