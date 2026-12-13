"""Regression coverage for Spa Client using only loopback TCP and Python's stdlib.

Run with a Python 3.11+ interpreter. No Home Assistant instance or spa is needed.
Optional SPACLIENT_SOURCE points to a copy of spaclient.py under test.
"""
import asyncio
from contextlib import suppress
import importlib.util
import logging
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch


def load_spaclient():
    source = Path(os.environ.get("SPACLIENT_SOURCE", Path(__file__).resolve().parents[1] / "custom_components/spaclient/spaclient.py"))
    for name in ("homeassistant", "homeassistant.util", "homeassistant.util.dt", "homeassistant.const", "homeassistant.util.unit_conversion", "spa_test_package", "spa_test_package.const"):
        sys.modules[name] = types.ModuleType(name)
    sys.modules["spa_test_package"].__path__ = [str(source.parent)]
    sys.modules["homeassistant"].util = sys.modules["homeassistant.util"]
    sys.modules["homeassistant.util"].dt = sys.modules["homeassistant.util.dt"]
    sys.modules["homeassistant.const"].UnitOfTemperature = types.SimpleNamespace(CELSIUS="C", FAHRENHEIT="F")
    sys.modules["homeassistant.util.unit_conversion"].TemperatureConverter = type("TemperatureConverter", (), {})
    sys.modules["spa_test_package.const"]._LOGGER = logging.getLogger("spaclient_transport_test")
    version_spec = importlib.util.spec_from_file_location(
        "spa_test_package.version",
        Path(__file__).resolve().parents[1] / "custom_components/spaclient/version.py",
    )
    version_module = importlib.util.module_from_spec(version_spec)
    sys.modules[version_spec.name] = version_module
    version_spec.loader.exec_module(version_module)
    spec = importlib.util.spec_from_file_location("spa_test_package.spaclient", source)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


spa_module = load_spaclient()


def frame(message_type, payload):
    """Encode a peer frame; checksum polynomial is part of the Balboa protocol."""
    content = bytes([5 + len(payload)]) + message_type + payload
    crc = 0xB5
    for value in content:
        for bit in range(7, -1, -1):
            high = crc & 0x80
            crc = ((crc << 1) & 0xFF) | ((value >> bit) & 1)
            if high:
                crc ^= 7
    for _ in range(8):
        crc = ((crc << 1) ^ (7 if crc & 0x80 else 0)) & 0xFF
    return b"~" + content + bytes([crc ^ 2]) + b"~"


def status_frame():
    payload = bytearray(24)
    payload[2], payload[3], payload[4] = 76, 12, 34
    payload[9], payload[20] = 1, 78
    return frame(b"\xff\xaf\x13", payload)


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.peers = asyncio.Queue()
        self.peer_writers = []
        self.peer_tasks = set()
        self.tasks = []
        self.spa = spa_module.spaclient("127.0.0.1")

        async def accepted(reader, writer):
            task = asyncio.current_task()
            self.peer_tasks.add(task)
            self.peer_writers.append(writer)
            await self.peers.put((reader, writer))
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                pass
            finally:
                writer.close()
                with suppress(OSError):
                    await writer.wait_closed()
                self.peer_tasks.discard(task)

        self.server = await asyncio.start_server(accepted, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        real_open_connection = asyncio.open_connection

        async def loopback_connection(host, requested_port, **kwargs):
            self.assertEqual(host, "127.0.0.1")
            self.assertEqual(requested_port, 4257)
            return await real_open_connection(host, port, **kwargs)

        self.patches = [
            patch.object(spa_module.asyncio, "open_connection", loopback_connection),
            patch.object(spa_module, "IO_TIMEOUT", 0.12),
            patch.object(spa_module, "REQUEST_TIMEOUT", 0.25),
        ]
        for item in self.patches:
            item.start()

    async def asyncTearDown(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.spa.close()
        self.server.close()
        for writer in self.peer_writers:
            writer.close()
        for task in tuple(self.peer_tasks):
            task.cancel()
        await asyncio.gather(*self.peer_tasks, return_exceptions=True)
        await self.server.wait_closed()
        for item in reversed(self.patches):
            item.stop()

    def task(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.append(task)
        return task

    async def connect(self):
        await self.spa.get_socket()
        return await asyncio.wait_for(self.peers.get(), 1)


    async def test_control_snapshot_heartbeat_and_reconnect(self):
        self.spa.additional_information_loaded = True
        self.spa.add_info_high_range_min = 80
        self.spa.add_info_high_range_max = 104
        self.spa.information_loaded = self.spa.preferences_loaded = True
        self.spa.configuration_loaded = self.spa.module_identification_loaded = True
        _, writer = await self.connect()
        payload = bytearray(24)
        payload[2], payload[9], payload[10], payload[20] = 76, 1, 4, 77
        packet = frame(b"\xff\xaf\x13", payload)
        self.assertIsNone(self.spa.get_control_status_snapshot())
        writer.write(packet)
        await writer.drain()
        await self.spa.read_msg()
        first = self.spa.get_control_status_snapshot()
        self.assertEqual((first["target"], first["minimum"], first["maximum"]), (38.5, 26.5, 40))
        self.assertEqual(first["range_name"], "High")
        writer.write(packet)
        await writer.drain()
        await self.spa.read_msg()
        second = self.spa.get_control_status_snapshot()
        self.assertEqual(second["sequence"], first["sequence"] + 1)
        self.assertGreaterEqual(second["received"], first["received"])
        await self.spa.close()
        self.assertIsNone(self.spa.get_control_status_snapshot())
        _, writer = await self.connect()
        self.assertIsNone(self.spa.get_control_status_snapshot())
        writer.write(packet)
        await writer.drain()
        await self.spa.read_msg()
        self.assertGreater(self.spa.get_control_status_snapshot()["sequence"], second["sequence"])

    async def test_control_snapshot_ignores_optimistic_mutations(self):
        self.spa.additional_information_loaded = True
        self.spa.add_info_high_range_min = 80
        self.spa.add_info_high_range_max = 104
        self.spa.information_loaded = self.spa.preferences_loaded = True
        self.spa.configuration_loaded = self.spa.module_identification_loaded = True
        _, writer = await self.connect()
        payload = bytearray(24)
        payload[2], payload[9], payload[10], payload[11], payload[20] = 76, 1, 4, 6, 77
        packet = frame(b"\xff\xaf\x13", payload)
        writer.write(packet)
        await writer.drain()
        await self.spa.read_msg()
        first = self.spa.get_control_status_snapshot()
        self.assertEqual((first["pump1"], first["pump2"]), ("High", "Low"))
        self.spa.pump1 = self.spa.pump2 = "Off"
        self.spa.temp_range = "Low"
        self.spa.temp_scale = "Fahrenheit"
        self.spa.set_temp = 56
        self.assertEqual(self.spa.get_control_status_snapshot(), first)
        writer.write(packet)
        await writer.drain()
        await self.spa.read_msg()
        next_snapshot = self.spa.get_control_status_snapshot()
        self.assertEqual(next_snapshot["sequence"], first["sequence"] + 1)
        self.assertEqual((next_snapshot["pump1"], next_snapshot["pump2"],
                          next_snapshot["target"], next_snapshot["range_name"]),
                         ("High", "Low", 38.5, "High"))
        payload[11] = 0
        writer.write(frame(b"\xff\xaf\x13", payload))
        await writer.drain()
        await self.spa.read_msg()
        final = self.spa.get_control_status_snapshot()
        self.assertEqual((final["pump1"], final["pump2"]), ("Off", "Off"))
        await self.spa.close()
        self.assertIsNone(self.spa.get_control_status_snapshot())

    async def test_physical_water_and_heater_are_packet_derived(self):
        self.spa.additional_information_loaded = True
        self.spa.add_info_high_range_min = 80
        self.spa.add_info_high_range_max = 104
        self.spa.information_loaded = self.spa.preferences_loaded = True
        self.spa.configuration_loaded = self.spa.module_identification_loaded = True
        _, writer = await self.connect()
        payload = bytearray(24)
        payload[2], payload[9], payload[10], payload[20] = 76, 1, 0x14, 77
        for raw_water, flags, water, heating in (
            (76, 0x14, 38., True), (77, 0x24, 38.5, False),
            (255, 0x04, None, False), (90, 0x34, None, None),
        ):
            payload[2], payload[10] = raw_water, flags
            writer.write(frame(b"\xff\xaf\x13", payload))
            await writer.drain()
            await self.spa.read_msg()
            self.spa.current_temp = 66
            self.spa.heating = 0
            snapshot = self.spa.get_control_status_snapshot()
            self.assertEqual(snapshot["water"], water)
            self.assertIs(snapshot["heating"], heating)

    async def test_circulation_is_from_accepted_packet_not_cached_mutation(self):
        self.spa.additional_information_loaded = True
        self.spa.add_info_high_range_min = 80
        self.spa.add_info_high_range_max = 104
        self.spa.information_loaded = self.spa.preferences_loaded = True
        self.spa.configuration_loaded = self.spa.module_identification_loaded = True
        _, writer = await self.connect()
        payload = bytearray(24)
        payload[2], payload[9], payload[10], payload[20] = 76, 1, 4, 77
        for raw, expected in ((0, False), (2, True), (4, False), (6, True)):
            payload[13] = raw
            packet = frame(b"\xff\xaf\x13", payload)
            writer.write(packet)
            await writer.drain()
            await self.spa.read_msg()
            self.spa.circ_pump = not expected
            self.assertIs(self.spa.get_control_status_snapshot()["circulation"], expected)
            writer.write(packet)
            await writer.drain()
            await self.spa.read_msg()
            self.assertIs(self.spa.get_control_status_snapshot()["circulation"], expected)

    async def test_native_mode_is_derived_from_packet_and_ready_in_rest_parses(self):
        self.spa.additional_information_loaded = True
        self.spa.add_info_high_range_min = 80
        self.spa.add_info_high_range_max = 104
        self.spa.information_loaded = self.spa.preferences_loaded = True
        self.spa.configuration_loaded = self.spa.module_identification_loaded = True
        _, writer = await self.connect()
        payload = bytearray(24)
        payload[2], payload[9], payload[10], payload[20] = 76, 1, 4, 77
        for f0, f1, mode, operation, expected in (
            (0,0,0,0,"ready"), (0,0,1,0,"rest"),
            (0,0,2,0,"ready_in_rest"), (0,0,3,0,"ready_in_rest"),
            (0,0,0x80,0,"ready"), (0,0,0x83,0,"ready_in_rest"), (5,0,0,0,"hold"),
            (0,0,0,0x40,"hold"), (0,0,0,1,"standby"),
            (1,0,0,0,"priming"), (0,1,0,0,"priming"),
            (0x17,0,0,0,"unknown"), (0,0,0,0x80,"unknown"),
        ):
            payload[0], payload[1], payload[5], payload[22] = f0, f1, mode, operation
            writer.write(frame(b"\xff\xaf\x13", payload))
            await writer.drain()
            await self.spa.read_msg()
            self.assertEqual(self.spa.get_control_status_snapshot()["native_mode"],expected)
            if mode == 3:
                self.assertEqual(self.spa.get_heat_mode(),"Ready in Rest")
            self.spa.heat_mode="Ready"
            self.spa.standby_mode=self.spa.hold_mode=0
            self.assertEqual(self.spa.get_control_status_snapshot()["native_mode"],expected)

    async def test_lights_use_accepted_packet_not_optimistic_state(self):
        self.spa.additional_information_loaded = True
        self.spa.add_info_high_range_min = 80
        self.spa.add_info_high_range_max = 104
        self.spa.information_loaded = self.spa.preferences_loaded = True
        self.spa.configuration_loaded = self.spa.module_identification_loaded = True
        self.spa.cfg_light_array = [1, 1]
        _, writer = await self.connect()
        payload = bytearray(24)
        payload[2], payload[9], payload[10], payload[20] = 76, 1, 4, 77
        for flags, expected in ((0, (False, False)), (3, (True, False)),
                                (12, (False, True)), (15, (True, True)),
                                (9, (None, None)), (6, (None, None))):
            payload[14] = flags
            writer.write(frame(b"\xff\xaf\x13", payload))
            await writer.drain()
            await self.spa.read_msg()
            actual=self.spa.get_control_status_snapshot()
            self.assertEqual((actual["light1"],actual["light2"]), expected)
            self.spa.light1=not self.spa.light1
            self.spa.light2=not self.spa.light2
            self.assertEqual(self.spa.get_control_status_snapshot(),actual)
        self.spa.cfg_light_array=[1,0]
        payload[14]=15
        writer.write(frame(b"\xff\xaf\x13",payload))
        await writer.drain()
        await self.spa.read_msg()
        actual=self.spa.get_control_status_snapshot()
        self.assertIs(actual["light1"],True)
        self.assertIsNone(actual["light2"])

    async def test_control_snapshot_rejects_bad_status_and_recovers(self):
        self.spa.additional_information_loaded = True
        self.spa.add_info_high_range_min = 80
        self.spa.add_info_high_range_max = 104
        self.spa.information_loaded = self.spa.preferences_loaded = True
        self.spa.configuration_loaded = self.spa.module_identification_loaded = True
        _, writer = await self.connect()
        payload = bytearray(24)
        payload[2], payload[9], payload[10], payload[20] = 76, 1, 4, 78
        packet = frame(b"\xff\xaf\x13", payload)
        writer.write(packet)
        await writer.drain()
        await self.spa.read_msg()
        first = self.spa.get_control_status_snapshot()
        corrupt = bytearray(packet)
        corrupt[-2] ^= 1
        writer.write(corrupt)
        await writer.drain()
        await self.spa.read_msg()
        self.assertEqual(self.spa.get_control_status_snapshot(), first)
        # Valid checksum but invalid payload, including partially parsed fields.
        payload[11] = 3  # reserved pump status is malformed
        writer.write(frame(b"\xff\xaf\x13", payload))
        await writer.drain()
        await self.spa.read_msg()
        self.assertIsNone(self.spa.get_control_status_snapshot())
        self.assertFalse(self.spa.get_connection_diagnostics()["status_connected"])
        writer.write(packet)
        await writer.drain()
        await self.spa.read_msg()
        self.assertEqual(self.spa.get_control_status_snapshot()["sequence"], first["sequence"] + 1)
        writer.write(frame(b"\xff\xaf\x13", b"\x00" * 21))
        await writer.drain()
        await self.spa.read_msg()
        self.assertIsNone(self.spa.get_control_status_snapshot())


    async def test_invalid_pump_codes_do_not_partially_update_status(self):
        self.spa.additional_information_loaded = True
        self.spa.add_info_high_range_min = 80
        self.spa.add_info_high_range_max = 104
        self.spa.information_loaded = self.spa.preferences_loaded = True
        self.spa.configuration_loaded = self.spa.module_identification_loaded = True
        _, writer = await self.connect()
        payload = bytearray(24)
        payload[2], payload[9], payload[10], payload[20] = 76, 1, 4, 78
        packet = frame(b"\xff\xaf\x13", payload)
        writer.write(packet)
        await writer.drain()
        await self.spa.read_msg()
        before = self.spa.get_control_status_snapshot()
        for index, shifts in ((11, (0, 2, 4, 6)), (12, (0, 2))):
            for shift in shifts:
                malformed = bytearray(payload)
                malformed[2] = 70
                malformed[index] = 3 << shift
                writer.write(frame(b"\xff\xaf\x13", malformed))
                await writer.drain()
                await self.spa.read_msg()
                self.assertEqual(self.spa.current_temp, 76)
                self.assertEqual(self.spa.set_temp, 78)
                self.assertIsNone(self.spa.get_control_status_snapshot())
        writer.write(packet)
        await writer.drain()
        await self.spa.read_msg()
        self.assertEqual(self.spa.get_control_status_snapshot()["sequence"],
                         before["sequence"] + 1)

    async def test_identical_status_updates_freshness_without_entity_notification(self):
        from unittest.mock import Mock
        listener = Mock()
        self.spa.add_listener(listener)
        _, writer = await self.connect()
        packet = status_frame()
        for _ in range(3):
            writer.write(packet)
            await writer.drain()
            await self.spa.read_msg()
        self.assertEqual(self.spa._control_status_sequence, 3)
        listener.assert_called_once()

    async def test_unchanged_status_reconciles_ignored_light_and_pump_toggles(self):
        self.spa.additional_information_loaded = True
        self.spa.add_info_high_range_min = 80
        self.spa.add_info_high_range_max = 104
        self.spa.information_loaded = self.spa.preferences_loaded = True
        self.spa.configuration_loaded = self.spa.module_identification_loaded = True
        self.spa.cfg_light_array = [1, 0]
        reader, writer = await self.connect()
        payload = bytearray(24)
        payload[2], payload[9], payload[10], payload[20] = 76, 1, 4, 78
        packet = frame(b"\xff\xaf\x13", payload)
        writer.write(packet)
        await writer.drain()
        await self.spa.read_msg()
        first = self.spa.get_control_status_snapshot()

        self.spa.set_light(1, True)
        self.spa.set_pump(2, "Low")
        self.assertTrue(self.spa.get_light(1))
        self.assertEqual(self.spa.get_pump(2), "Low")
        self.assertEqual(self.spa.get_control_status_snapshot(), first)
        expected = frame(b"\x0a\xbf\x11", b"\x11\x00") + frame(b"\x0a\xbf\x11", b"\x05\x00")
        self.assertEqual(await asyncio.wait_for(reader.readexactly(len(expected)), .5), expected)
        await asyncio.sleep(0)
        updates = []
        self.spa.add_listener(lambda: updates.append((self.spa.get_light(1), self.spa.get_pump(2))))

        # The gateway ignores both commands and repeats its original status.
        for _ in range(2):
            writer.write(packet)
            await writer.drain()
            await self.spa.read_msg()
        self.assertFalse(self.spa.get_light(1))
        self.assertEqual(self.spa.get_pump(2), "Off")
        self.assertEqual(updates, [(False, "Off")])
        snapshot = self.spa.get_control_status_snapshot()
        self.assertEqual(snapshot["sequence"], first["sequence"] + 2)
        self.assertFalse(snapshot["light1"])
        self.assertEqual(snapshot["pump2"], "Off")
        # Reconciliation is observation only: no repeated toggle is sent.
        with self.assertRaises(TimeoutError):
            await asyncio.wait_for(reader.read(1), .05)

    async def test_keepalive_missing_fault_log_does_not_disconnect(self):
        self.spa.fault_log_loaded = False
        keepalive = self.task(self.spa.keep_alive_call())
        background_reader = self.task(self.spa.read_all_msg())
        reader, writer = await asyncio.wait_for(self.peers.get(), .5)
        request = frame(b"\x0a\xbf\x22", b"\x20\x00\x00")
        self.assertEqual(await asyncio.wait_for(reader.readexactly(len(request)), .5), request)

        async def status_only():
            # This gateway starts publishing only after the read-only request
            # and never sends a fault-log response. Exercise the normal reader
            # for longer than the initialization response deadline.
            while True:
                writer.write(status_frame())
                await writer.drain()
                await asyncio.sleep(.03)

        self.task(status_only())
        await asyncio.sleep(spa_module.REQUEST_TIMEOUT + .15)
        self.assertIsNotNone(self.spa.socket_s)
        self.assertTrue(self.spa.socket_is_connected)
        self.assertFalse(self.spa.fault_log_loaded)
        self.assertFalse(keepalive.done())
        self.assertFalse(background_reader.done())
        self.assertGreaterEqual(self.spa._control_status_sequence, 3)

    async def test_reconnect_probes_new_gateway_before_reader_timeout(self):
        with patch.object(spa_module, "KEEPALIVE_INTERVAL", .2, create=True):
            self.task(self.spa.keep_alive_call())
            self.task(self.spa.read_all_msg())
            request = frame(b"\x0a\xbf\x22", b"\x20\x00\x00")
            for attempt in range(2):
                reader, writer = await asyncio.wait_for(self.peers.get(), 1)
                self.assertEqual(
                    await asyncio.wait_for(reader.readexactly(len(request)), .5), request
                )
                first_sequence = self.spa._control_status_sequence
                writer.write(status_frame())
                await writer.drain()
                async with asyncio.timeout(.3):
                    while self.spa._control_status_sequence == first_sequence:
                        await asyncio.sleep(.005)
                self.assertTrue(self.spa.socket_is_connected)
                self.assertEqual(self.spa.get_connection_diagnostics()["attempts"], attempt + 1)
                if attempt == 0:
                    writer.close()
                    await writer.wait_closed()
            self.assertEqual(self.spa.get_connection_diagnostics()["status_losses"], 1)
            self.assertIsNone(self.spa.get_connection_diagnostics()["outage_seconds"])

    async def test_nonstatus_traffic_cannot_keep_stale_physical_status_connected(self):
        _, writer = await self.connect()
        writer.write(status_frame())
        await writer.drain()
        self.assertTrue(await self.spa.read_msg())
        self.assertTrue(self.spa.socket_is_connected)
        original = self.spa.socket_s
        async def unrelated_traffic():
            with suppress(OSError):
                while True:
                    writer.write(frame(b"\x01\x02\x03", b"\x00"))
                    await writer.drain()
                    await asyncio.sleep(.02)
        with patch.object(spa_module, "STATUS_TIMEOUT", .25):
            self.task(unrelated_traffic())
            self.task(self.spa.read_all_msg())
            async with asyncio.timeout(1.5):
                while self.spa.socket_s is original:
                    await asyncio.sleep(.01)
        health=self.spa.get_connection_diagnostics()
        self.assertFalse(health["tcp_open"])
        self.assertFalse(health["status_connected"])
        self.assertEqual(health["last_disconnect_reason"], "status_timeout")
        self.assertEqual(health["status_losses"], 1)
        self.assertIsNone(self.spa.get_control_status_snapshot())
        self.task(self.spa.keep_alive_call())
        _, replacement=await asyncio.wait_for(self.peers.get(), 1)
        replacement.write(status_frame())
        await replacement.drain()
        async with asyncio.timeout(1):
            while not self.spa.socket_is_connected:
                await asyncio.sleep(.01)
        self.assertEqual(self.spa.get_connection_diagnostics()["attempts"],2)
        self.assertIsNone(self.spa.get_connection_diagnostics()["outage_seconds"])

    async def test_nonstatus_traffic_without_initial_status_is_bounded(self):
        _, writer = await self.connect()
        original=self.spa.socket_s
        async def unrelated_traffic():
            with suppress(OSError):
                while True:
                    writer.write(frame(b"\x01\x02\x03", b"\x00"))
                    await writer.drain()
                    await asyncio.sleep(.02)
        with patch.object(spa_module, "STATUS_TIMEOUT", .25):
            self.task(unrelated_traffic())
            self.task(self.spa.read_all_msg())
            async with asyncio.timeout(1.5):
                while self.spa.socket_s is original:
                    await asyncio.sleep(.01)
        health=self.spa.get_connection_diagnostics()
        self.assertEqual(health["last_disconnect_reason"],"status_timeout")
        self.assertEqual(health["status_losses"],0)
        self.assertIsNotNone(health["outage_seconds"])

    async def test_identical_physical_heartbeats_renew_status_deadline(self):
        _, writer=await self.connect()
        original=self.spa.socket_s
        async def heartbeats():
            with suppress(OSError):
                while True:
                    writer.write(status_frame())
                    await writer.drain()
                    await asyncio.sleep(.03)
        with patch.object(spa_module,"STATUS_TIMEOUT",.25):
            self.task(heartbeats())
            self.task(self.spa.read_all_msg())
            await asyncio.sleep(.65)
            self.assertIs(self.spa.socket_s,original)
            self.assertTrue(self.spa.socket_is_connected)
            self.assertGreater(self.spa._control_status_sequence,2)

    async def test_validation_probes_gateway_waiting_for_first_request(self):
        validation = self.task(self.spa.validate_connection())
        reader, writer = await asyncio.wait_for(self.peers.get(), .5)
        request = frame(b"\x0a\xbf\x22", b"\x20\x00\x00")
        self.assertEqual(await asyncio.wait_for(reader.readexactly(len(request)), .5), request)
        writer.write(status_frame())
        await writer.drain()
        self.assertTrue(await asyncio.wait_for(validation, .3))

    async def test_old_keepalive_drain_failure_preserves_replacement(self):
        await self.connect()
        original_writer = self.spa.socket_s
        started = asyncio.Event()
        release = asyncio.Event()

        async def delayed_failure():
            started.set()
            await release.wait()
            raise OSError("old transport failed")

        with patch.object(original_writer, "drain", delayed_failure):
            keepalive = self.task(self.spa.keep_alive_call())
            await asyncio.wait_for(started.wait(), .3)
            self.spa._disconnect()
            _, replacement_peer = await self.connect()
            replacement = self.spa.socket_s
            release.set()
            await asyncio.sleep(.01)
            self.assertIs(self.spa.socket_s, replacement)
            self.assertFalse(replacement.is_closing())
            self.assertFalse(keepalive.done())
            replacement_peer.write(status_frame())
            await replacement_peer.drain()
            await self.spa.read_msg()
            self.assertTrue(self.spa.socket_is_connected)
            self.assertEqual(self.spa.get_connection_diagnostics()["status_losses"], 0)

    async def test_keepalive_drain_timeout_closes_failed_transport(self):
        await self.connect()
        writer = self.spa.socket_s

        async def blocked_drain():
            await asyncio.Future()

        with patch.object(writer, "drain", blocked_drain):
            self.assertFalse(await asyncio.wait_for(self.spa._send_keepalive(), .4))
        diagnostic = self.spa.get_connection_diagnostics()
        self.assertFalse(diagnostic["tcp_open"])
        self.assertEqual(diagnostic["last_disconnect_reason"], "write_timeout")
        self.assertIsNotNone(diagnostic["outage_seconds"])

    async def test_connection_diagnostics_distinguish_tcp_and_status(self):
        with patch.object(spa_module.asyncio, "open_connection",
                          side_effect=OSError("unreachable")):
            self.assertFalse(await self.spa.get_socket())
        failed = self.spa.get_connection_diagnostics()
        self.assertEqual(failed["client_version"], sys.modules["spa_test_package.version"].CLIENT_VERSION)
        self.assertEqual(failed["attempts"], 1)
        self.assertEqual(failed["tcp_failures"], 1)
        self.assertFalse(failed["tcp_open"])
        self.assertEqual(failed["last_disconnect_reason"], "connect_error")
        self.assertEqual(failed["last_tcp_error_type"], "OSError")
        self.assertIsNotNone(failed["outage_seconds"])
        _, writer = await self.connect()
        pending = self.spa.get_connection_diagnostics()
        self.assertTrue(pending["tcp_open"])
        self.assertFalse(pending["status_connected"])
        writer.write(status_frame())
        await writer.drain()
        await self.spa.read_msg()
        ready = self.spa.get_connection_diagnostics()
        self.assertTrue(ready["status_connected"])
        self.assertIsNone(ready["outage_seconds"])
        self.assertIsNotNone(ready["status_age_seconds"])
        self.assertEqual(ready["attempts"], 2)
        writer.close()
        await writer.wait_closed()
        await self.spa.read_msg()
        lost = self.spa.get_connection_diagnostics()
        self.assertEqual(lost["status_losses"], 1)
        self.assertEqual(lost["tcp_failures"], 1)
        self.assertIsNotNone(lost["outage_seconds"])
        self.assertIsNone(lost["status_age_seconds"])
        self.assertEqual(lost["last_disconnect_reason"], "read_eof")

    async def test_missing_initial_status_is_an_outage(self):
        await self.connect()
        self.assertFalse(await self.spa.read_msg())
        diagnostic = self.spa.get_connection_diagnostics()
        self.assertFalse(diagnostic["tcp_open"])
        self.assertFalse(diagnostic["status_connected"])
        self.assertEqual(diagnostic["last_disconnect_reason"], "read_timeout")
        self.assertIsNotNone(diagnostic["outage_seconds"])
        self.assertEqual(diagnostic["status_losses"], 0)
        self.assertEqual(diagnostic["tcp_failures"], 0)

    async def test_intentional_close_and_reader_cancellation_are_not_outages(self):
        for cancel_reader in (False, True):
            with self.subTest(cancel_reader=cancel_reader):
                _, writer = await self.connect()
                writer.write(status_frame())
                await writer.drain()
                await self.spa.read_msg()
                self.assertTrue(self.spa.socket_is_connected)
                pending_read = self.task(self.spa.read_msg())
                await asyncio.sleep(.01)
                with self.assertNoLogs("spaclient_transport_test", level="WARNING"):
                    if cancel_reader:
                        pending_read.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await pending_read
                    await self.spa.close()
                    if not cancel_reader:
                        await pending_read
                diagnostic = self.spa.get_connection_diagnostics()
                self.assertFalse(diagnostic["tcp_open"])
                self.assertFalse(diagnostic["status_connected"])
                self.assertEqual(diagnostic["status_losses"], 0)
                self.assertIsNone(diagnostic["outage_seconds"])
                self.assertIsNone(diagnostic["last_disconnect_reason"])

    async def test_diagnostics_do_not_report_a_closing_writer_as_connected(self):
        _, writer = await self.connect()
        writer.write(status_frame())
        await writer.drain()
        await self.spa.read_msg()
        self.spa.socket_s.close()
        diagnostic = self.spa.get_connection_diagnostics()
        self.assertFalse(diagnostic["tcp_open"])
        self.assertFalse(diagnostic["status_connected"])

    async def test_fragmented_frame_waits_for_complete_payload(self):
        _, writer = await self.connect()
        read_task = self.task(self.spa.read_msg())
        packet = status_frame()
        # Split the marker, length, type and body separately; TCP is a byte stream.
        cuts = [1, 2, 4, 12, len(packet)]
        begin = 0
        for end in cuts:
            writer.write(packet[begin:end])
            await writer.drain()
            await asyncio.sleep(0.005)
            if end < len(packet):
                self.assertFalse(read_task.done(), "Partial frame was parsed prematurely")
            begin = end
        await asyncio.wait_for(read_task, 1)
        self.assertTrue(self.spa.socket_is_connected)
        self.assertEqual(self.spa.current_temp, 76)
        self.assertEqual(self.spa.set_temp, 78)
        self.assertEqual(self.spa.minute, 34)

    async def test_coalesced_frames_remain_separate(self):
        _, writer = await self.connect()
        writer.write(status_frame() + frame(b"\x0a\xbf\x2e", b"\x0a\x00\x01\x80\x00\x00"))
        await writer.drain()
        await self.spa.read_msg()
        await self.spa.read_msg()
        self.assertEqual(self.spa.current_temp, 76)
        self.assertTrue(self.spa.configuration_loaded)
        self.assertEqual(self.spa.cfg_pump_array[:2], [2, 2])
        self.assertEqual(self.spa.cfg_light_array, [1, 0])
        self.assertEqual(self.spa.cfg_circ_pump_array, [1])

    async def test_silent_peer_times_out_without_blocking_event_loop(self):
        ticks = []

        async def heartbeat():
            while True:
                ticks.append(asyncio.get_running_loop().time())
                await asyncio.sleep(0.005)

        heartbeat_task = self.task(heartbeat())
        start = asyncio.get_running_loop().time()
        connected = await asyncio.wait_for(self.spa.validate_connection(), 0.8)
        elapsed = asyncio.get_running_loop().time() - start
        heartbeat_task.cancel()
        self.assertFalse(connected)
        self.assertLess(elapsed, 0.8)
        self.assertGreaterEqual(len(ticks), 8, "A silent spa starved unrelated HA tasks")
        self.assertIsNone(self.spa.socket_s)

    async def test_validation_deadline_survives_continuous_nonstatus_frames(self):
        async def noise():
            _, writer = await self.peers.get()
            packet = frame(b"\x0a\xbf\x2b", b"\x01")
            while True:
                writer.write(packet)
                await writer.drain()
                await asyncio.sleep(0.01)

        self.task(noise())
        connected = await asyncio.wait_for(self.spa.validate_connection(), 0.8)
        self.assertFalse(connected)
        self.assertIsNone(self.spa.socket_s)
        diagnostic = self.spa.get_connection_diagnostics()
        self.assertEqual(diagnostic["last_disconnect_reason"], "validation_timeout")
        self.assertIsNotNone(diagnostic["outage_seconds"])

    async def test_request_deadline_survives_unrelated_status_frames(self):
        _, writer = await self.connect()

        async def unrelated_frames():
            while True:
                writer.write(status_frame())
                await writer.drain()
                await asyncio.sleep(0.01)

        self.task(unrelated_frames())
        with self.assertRaises((TimeoutError, ConnectionError)):
            await asyncio.wait_for(self.spa.send_information_request(), 0.8)
        self.assertFalse(self.spa.information_loaded)
        diagnostic = self.spa.get_connection_diagnostics()
        self.assertEqual(diagnostic["last_disconnect_reason"], "request_timeout")
        self.assertIsNotNone(diagnostic["outage_seconds"])
        self.assertEqual(diagnostic["status_losses"], 1)

    async def test_eof_disconnects_and_identical_status_reconnects(self):
        _, writer = await self.connect()
        packet = status_frame()
        writer.write(packet)
        await writer.drain()
        await self.spa.read_msg()
        self.assertTrue(self.spa.socket_is_connected)
        writer.close()
        await writer.wait_closed()
        await asyncio.wait_for(self.spa.read_msg(), 0.5)
        self.assertFalse(self.spa.socket_is_connected)
        self.assertIsNone(self.spa.socket_s)
        _, replacement = await self.connect()
        replacement.write(packet)
        await replacement.drain()
        await self.spa.read_msg()
        self.assertTrue(self.spa.socket_is_connected)

    async def test_eof_in_partial_frame_closes_transport(self):
        _, writer = await self.connect()
        writer.write(status_frame()[:8])
        await writer.drain()
        writer.close()
        await writer.wait_closed()
        await asyncio.wait_for(self.spa.read_msg(), 0.5)
        self.assertFalse(self.spa.socket_is_connected)
        self.assertIsNone(self.spa.socket_s)

    async def test_old_reader_failure_does_not_close_replacement_connection(self):
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                await self.connect()
                started = asyncio.Event()
                release = asyncio.Event()

                class DelayedEOF:
                    async def readexactly(self, size):
                        started.set()
                        await release.wait()
                        raise asyncio.IncompleteReadError(b"", size)

                self.spa._reader = DelayedEOF()
                old_read = self.task(self.spa.read_msg())
                await started.wait()
                self.spa._disconnect()
                _, replacement_peer = await self.connect()
                replacement_writer = self.spa.socket_s
                if cancelled:
                    old_read.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await old_read
                else:
                    release.set()
                    await old_read
                self.assertIs(self.spa.socket_s, replacement_writer)
                self.assertFalse(replacement_writer.is_closing())
                replacement_peer.write(status_frame())
                await replacement_peer.drain()
                await self.spa.read_msg()
                self.assertTrue(self.spa.socket_is_connected)
                await self.spa.close()

    async def test_command_wire_bytes_are_unchanged(self):
        reader, _ = await self.connect()
        self.spa.send_toggle_message(0x04)
        self.spa.send_message(b"\x0a\xbf\x20", b"\x4e")
        expected = bytes.fromhex("7e070abf110400857e7e060abf204eff7e")
        self.assertEqual(await asyncio.wait_for(reader.readexactly(len(expected)), 0.5), expected)

    async def test_cancelling_validation_closes_connection(self):
        validation = self.task(self.spa.validate_connection())
        reader, _ = await asyncio.wait_for(self.peers.get(), 0.5)
        request = frame(b"\x0a\xbf\x22", b"\x20\x00\x00")
        self.assertEqual(await reader.readexactly(len(request)), request)
        await asyncio.sleep(0.01)
        validation.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await validation
        self.assertIsNone(self.spa.socket_s)
        self.assertEqual(await asyncio.wait_for(reader.read(), 0.5), b"")

    async def test_cancelling_validation_during_probe_closes_connection(self):
        reader, _ = await self.connect()
        writer = self.spa.socket_s
        started = asyncio.Event()

        async def blocked_drain():
            started.set()
            await asyncio.Future()

        with patch.object(writer, "drain", blocked_drain):
            validation = self.task(self.spa.validate_connection())
            await asyncio.wait_for(started.wait(), .3)
            validation.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await validation
        self.assertIsNone(self.spa.socket_s)
        self.assertEqual(self.spa.get_connection_diagnostics()["status_losses"], 0)
        self.assertIsNone(self.spa.get_connection_diagnostics()["outage_seconds"])
        request = frame(b"\x0a\xbf\x22", b"\x20\x00\x00")
        self.assertEqual(await asyncio.wait_for(reader.read(), .3), request)

    async def test_close_unblocks_pending_reader_and_is_idempotent(self):
        reader, _ = await self.connect()
        pending = self.task(self.spa.read_msg())
        await asyncio.sleep(0.01)
        await self.spa.close()
        await asyncio.wait_for(pending, 0.5)
        await self.spa.close()
        self.assertIsNone(self.spa.socket_s)
        self.assertFalse(self.spa.socket_is_connected)
        self.assertEqual(await asyncio.wait_for(reader.read(), 0.5), b"")



def load_functions(path, names, namespace):
    """Run actual lifecycle functions with narrow HA stand-ins, without HA imports."""
    import ast

    tree = ast.parse(path.read_text(), filename=str(path))
    selected = [
        node for node in tree.body
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) and node.name in names
    ]
    if {node.name for node in selected} != set(names):
        raise AssertionError("A lifecycle function under test was removed or renamed")
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


class ConfigEntryNotReady(Exception):
    pass


class CannotConnect(Exception):
    pass


class AlreadyConfigured(Exception):
    pass


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from unittest.mock import AsyncMock, Mock

        self.created_tasks = []
        self.stop_callbacks = []
        self.unload_callbacks = []
        self.spa = spa_module.spaclient("127.0.0.1")
        self.spa.socket_is_connected = True
        self.spa.validate_connection = AsyncMock(return_value=True)
        self.spa.close = AsyncMock(wraps=self.spa.close)
        self.spa.set_current_time = AsyncMock()
        for name in (
            "send_additional_information_request", "send_configuration_request",
            "send_fault_log_request", "send_filter_cycles_request",
            "send_gfci_test_request", "send_information_request",
            "send_module_identification_request", "send_preferences_request",
        ):
            setattr(self.spa, name, AsyncMock())

        async def background():
            await asyncio.Future()

        self.spa.keep_alive_call = background
        self.spa.read_all_msg = background

        def create_background(coroutine, name):
            task = asyncio.create_task(coroutine, name=name)
            self.created_tasks.append(task)
            return task

        def stop_listener(event, callback):
            self.assertEqual(event, "homeassistant_stop")
            self.stop_callbacks.append(callback)
            return Mock()

        self.entry = types.SimpleNamespace(
            entry_id="test_entry", title="Spa Client", data={"host": "127.0.0.1"},
            options={"sync_time": True}, add_update_listener=Mock(return_value=Mock()),
            async_on_unload=self.unload_callbacks.append,
        )
        self.hass = types.SimpleNamespace(
            data={"spaclient": {}}, async_create_background_task=create_background,
            config_entries=types.SimpleNamespace(
                async_forward_entry_setups=AsyncMock(),
                async_unload_platforms=AsyncMock(return_value=True),
                async_entries=Mock(return_value=[]),
            ),
            bus=types.SimpleNamespace(async_listen_once=stop_listener),
        )
        self.registry = types.SimpleNamespace(
            async_get_entity_id=Mock(return_value=None), async_remove=Mock()
        )
        namespace = {
            "asyncio": asyncio, "spaclient": lambda host: self.spa,
            "er": types.SimpleNamespace(async_get=lambda hass: self.registry),
            "SPA": "spa", "DOMAIN": "spaclient", "CONF_HOST": "host",
            "CONF_SYNC_TIME": "sync_time", "SPACLIENT_COMPONENTS": ["climate"],
            "EVENT_HOMEASSISTANT_STOP": "homeassistant_stop",
            "ConfigEntryNotReady": ConfigEntryNotReady,
            "CannotConnect": CannotConnect, "AlreadyConfigured": AlreadyConfigured,
            "_LOGGER": logging.getLogger("spaclient_lifecycle_test"),
            "CLIENT_VERSION": spa_module.CLIENT_VERSION,
        }
        source_dir = Path(spa_module.__file__).parent
        self.functions = load_functions(
            source_dir / "__init__.py",
            {"async_setup_entry", "async_unload_entry", "_async_close", "update_listener", "_remove_standby_switch"},
            namespace,
        )
        load_functions(source_dir / "config_flow.py", {"validate_input"}, namespace)

    async def asyncTearDown(self):
        for task in self.created_tasks:
            task.cancel()
        await asyncio.gather(*self.created_tasks, return_exceptions=True)
        await self.spa.close()

    async def setup(self):
        result = await self.functions["async_setup_entry"](self.hass, self.entry)
        await asyncio.sleep(0)
        return result

    def assert_tasks_stopped(self):
        self.assertTrue(all(task.done() for task in self.created_tasks))
        self.assertTrue(all(task.cancelled() for task in self.created_tasks))

    async def test_setup_removes_the_old_standby_switch(self):
        self.spa.id_macaddr = "00:15:27:aa:bb:cc"
        self.registry.async_get_entity_id.return_value = "switch.spa_client_standby_mode"
        self.assertTrue(await self.setup())
        self.registry.async_get_entity_id.assert_called_once_with("switch", "spaclient", "001527aabbcc#standby_mode")
        self.registry.async_remove.assert_called_once_with("switch.spa_client_standby_mode")

    async def test_setup_without_old_standby_switch_removes_nothing(self):
        self.assertTrue(await self.setup())
        self.registry.async_remove.assert_not_called()

    async def test_failed_connection_preserves_only_failure_diagnostics(self):
        self.spa.validate_connection = spa_module.spaclient.validate_connection.__get__(self.spa)
        with patch.object(spa_module.asyncio, "open_connection",
                          side_effect=ConnectionRefusedError("private network address")):
            with self.assertRaises(ConfigEntryNotReady) as raised:
                await self.setup()
        self.assertIn(spa_module.CLIENT_VERSION, str(raised.exception))
        self.assertIn("connect_error: ConnectionRefusedError", str(raised.exception))
        self.assertNotIn("private", str(raised.exception))
        data = self.hass.data["spaclient"][self.entry.entry_id]
        self.assertEqual(set(data), {"setup_failure"})
        failure = data["setup_failure"]
        self.assertEqual(failure["last_tcp_error_type"], "ConnectionRefusedError")
        self.assertEqual(failure["tcp_failures"], 1)
        self.assertFalse(failure["tcp_open"])
        self.assertIsNotNone(failure["outage_seconds"])
        self.assertIsNone(self.spa.get_connection_diagnostics()["outage_seconds"])
        self.assertEqual(self.created_tasks, [])
        self.assertEqual(self.unload_callbacks, [])
        self.spa.close.assert_awaited_once()

    async def test_setup_timeout_preserves_reason_without_historical_tcp_error(self):
        self.spa._last_connection_error = "ConnectionRefusedError"

        async def missing_information():
            self.spa._disconnect(reason="request_timeout")
            raise TimeoutError("private network address")

        self.spa.send_information_request.side_effect = missing_information
        with self.assertRaises(ConfigEntryNotReady) as raised:
            await self.setup()
        self.assertIn("request_timeout", str(raised.exception))
        self.assertNotIn("ConnectionRefusedError", str(raised.exception))
        self.assertNotIn("private", str(raised.exception))
        failure = self.hass.data["spaclient"][self.entry.entry_id]["setup_failure"]
        self.assertEqual(failure["last_disconnect_reason"], "request_timeout")
        self.assertIsNotNone(failure["outage_seconds"])
        self.assertEqual(self.created_tasks, [])
        self.spa.close.assert_awaited_once()

    async def test_successful_retry_replaces_failure_snapshot(self):
        self.spa.validate_connection.return_value = False
        with self.assertRaises(ConfigEntryNotReady):
            await self.setup()
        self.assertIn("setup_failure", self.hass.data["spaclient"][self.entry.entry_id])
        self.spa.validate_connection.return_value = True
        self.assertTrue(await self.setup())
        data = self.hass.data["spaclient"][self.entry.entry_id]
        self.assertNotIn("setup_failure", data)
        self.assertIs(data["spa"], self.spa)

    async def test_failed_platform_setup_cancels_created_tasks(self):
        self.hass.config_entries.async_forward_entry_setups.side_effect = RuntimeError("Platform failed")
        with self.assertRaisesRegex(RuntimeError, "Platform failed"):
            await self.setup()
        self.assertEqual(len(self.created_tasks), 3)
        self.assert_tasks_stopped()
        self.assertEqual(self.hass.data["spaclient"], {})
        self.assertEqual(self.unload_callbacks, [])
        self.spa.close.assert_awaited_once()

    async def test_cancelled_setup_closes_connection(self):
        started = asyncio.Event()

        async def wait_for_status():
            started.set()
            await asyncio.Future()

        self.spa.validate_connection.side_effect = wait_for_status
        setup = asyncio.create_task(self.setup())
        await started.wait()
        setup.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await setup
        self.assertEqual(self.hass.data["spaclient"], {})
        self.spa.close.assert_awaited_once()

    async def test_unload_cancels_reader_keepalive_and_sync_timer(self):
        self.assertTrue(await self.setup())
        self.assertEqual(len(self.created_tasks), 3)
        self.assertFalse(any(task.done() for task in self.created_tasks))
        # Uses the real spa object's connection getter to catch wrong method names.
        self.spa.set_current_time.assert_awaited_once()
        self.assertEqual(len(self.unload_callbacks), 2)
        self.assertTrue(await self.functions["async_unload_entry"](self.hass, self.entry))
        self.assert_tasks_stopped()
        self.assertEqual(self.hass.data["spaclient"], {})
        self.spa.close.assert_awaited_once()

    async def test_unload_waits_for_original_writer_while_reader_is_cancelled(self):
        from unittest.mock import AsyncMock, Mock

        reading = asyncio.Event()

        async def blocked_read(length):
            reading.set()
            await asyncio.Future()

        writer = Mock(wait_closed=AsyncMock())
        self.spa.socket_s = writer
        self.spa._reader = types.SimpleNamespace(readexactly=blocked_read)
        self.spa.read_all_msg = self.spa.read_msg
        await self.setup()
        await asyncio.wait_for(reading.wait(), 1)
        self.assertTrue(await self.functions["async_unload_entry"](self.hass, self.entry))
        writer.close.assert_called_once_with()
        writer.wait_closed.assert_awaited_once_with()
        self.assert_tasks_stopped()
        self.assertIsNone(self.spa.socket_s)
        self.assertIsNone(self.spa._reader)
        self.assertEqual(self.spa.get_connection_diagnostics()["status_losses"], 0)

    async def test_failed_unload_preserves_connection_and_background_tasks(self):
        await self.setup()
        self.hass.config_entries.async_unload_platforms.return_value = False
        self.assertFalse(await self.functions["async_unload_entry"](self.hass, self.entry))
        self.assertIn(self.entry.entry_id, self.hass.data["spaclient"])
        self.assertFalse(any(task.done() for task in self.created_tasks))
        self.spa.close.assert_not_awaited()
        self.assertTrue(self.spa.socket_is_connected)

    async def test_options_replace_sync_timer_and_disabling_cancels_it(self):
        await self.setup()
        data = self.hass.data["spaclient"][self.entry.entry_id]
        first = data["sync_time_task"]
        await self.functions["update_listener"](self.hass, self.entry)
        await asyncio.sleep(0)
        second = data["sync_time_task"]
        self.assertIsNot(first, second)
        self.assertTrue(first.cancelled())
        self.assertFalse(second.done())
        self.assertEqual(self.spa.set_current_time.await_count, 2)
        self.entry.options["sync_time"] = False
        await self.functions["update_listener"](self.hass, self.entry)
        self.assertTrue(second.cancelled())
        self.assertIsNone(data["sync_time_task"])
        self.assertEqual(sum(not task.done() for task in self.created_tasks), 2)

    async def test_home_assistant_stop_cancels_all_background_tasks(self):
        await self.setup()
        self.assertEqual(len(self.stop_callbacks), 1)
        await self.stop_callbacks[0](None)
        self.assert_tasks_stopped()
        self.spa.close.assert_awaited_once()

    async def test_config_flow_always_closes_validation_connection(self):
        for result in (True, False, TimeoutError("No reply"), asyncio.CancelledError()):
            with self.subTest(result=type(result).__name__ + str(result)):
                self.spa.close.reset_mock()
                self.spa.validate_connection.reset_mock()
                self.spa.validate_connection.side_effect = result if isinstance(result, BaseException) else None
                self.spa.validate_connection.return_value = result
                if result is True:
                    await self.functions["validate_input"](self.hass, self.entry.data)
                else:
                    error = CannotConnect if result is False else type(result)
                    with self.assertRaises(error):
                        await self.functions["validate_input"](self.hass, self.entry.data)
                self.spa.close.assert_awaited_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
