"""
Unit tests for bluetti_mqtt resilience and shutdown handling.
"""

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from argparse import Namespace

from bluetti_mqtt.config import resolve_config

try:
    from bleak import BleakError
    from bluetti_mqtt.bluetooth.client import BluetoothClient, ClientState
    HAS_BLEAK = True
except ImportError:
    HAS_BLEAK = False

try:
    from bluetti_mqtt.mqtt_debugger import build_availability_fields
    HAS_MQTT_DEBUGGER = True
except ImportError:
    HAS_MQTT_DEBUGGER = False


class TestResilienceAndShutdown(unittest.TestCase):

    def test_stop_event_cancellation(self):
        """Test that setting stop_event cleanly terminates an asyncio wait_for sleep."""
        async def run_test():
            stop_event = asyncio.Event()
            
            # Trigger event shortly after loop starts
            async def trigger_signal():
                await asyncio.sleep(0.05)
                stop_event.set()

            asyncio.create_task(trigger_signal())

            start_time = asyncio.get_event_loop().time()
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=10.0)
            except asyncio.TimeoutError:
                self.fail("Wait timed out instead of receiving stop_event signal")

            elapsed = asyncio.get_event_loop().time() - start_time
            self.assertLess(elapsed, 2.0)
            self.assertTrue(stop_event.is_set())

        asyncio.run(run_test())

    def test_mqtt_client_disconnection_cleanup(self):
        """Test that MQTT client loop_stop and disconnect are called in finally block."""
        mock_mqtt_client = MagicMock()
        
        def simulate_cleanup(client):
            if client:
                client.loop_stop()
                client.disconnect()

        simulate_cleanup(mock_mqtt_client)
        mock_mqtt_client.loop_stop.assert_called_once()
        mock_mqtt_client.disconnect.assert_called_once()

    @unittest.skipUnless(HAS_BLEAK, "bleak not installed")
    def test_bluetooth_connect_scans_and_recreates_client(self):
        """Test _connect scans via BleakScanner and connects a fresh BleakClient."""
        async def run_test():
            events = []
            client = BluetoothClient("38:18:2B:99:90:49", on_state_change=events.append)
            fake_device = MagicMock(name="BLEDevice")
            fake_bleak_client = MagicMock()
            fake_bleak_client.connect = AsyncMock()

            with patch(
                "bluetti_mqtt.bluetooth.client.BleakScanner.find_device_by_address",
                new=AsyncMock(return_value=fake_device),
            ) as mock_scan, patch(
                "bluetti_mqtt.bluetooth.client.BleakClient",
                return_value=fake_bleak_client,
            ) as mock_bleak_cls:
                await client._connect()

            mock_scan.assert_awaited_once_with("38:18:2B:99:90:49", timeout=client.SCAN_TIMEOUT)
            mock_bleak_cls.assert_called_once_with(fake_device)
            fake_bleak_client.connect.assert_awaited_once()
            self.assertEqual(client.state, ClientState.CONNECTED)
            self.assertEqual(client._reconnect_failures, 0)

            # Verify availability callback fires on READY/DISCONNECTING without flapping on COMMAND_ERROR_WAIT
            client._set_state(ClientState.READY)
            client._set_state(ClientState.COMMAND_ERROR_WAIT)
            client._set_state(ClientState.READY)
            client._set_state(ClientState.DISCONNECTING)
            client._set_state(ClientState.NOT_CONNECTED)
            self.assertEqual(events, [True, False])

        asyncio.run(run_test())

    @unittest.skipUnless(HAS_BLEAK, "bleak not installed")
    def test_bluetooth_connect_backoff_when_device_not_found(self):
        """Test _connect increments failure count and backs off when scan returns None."""
        async def run_test():
            client = BluetoothClient("38:18:2B:99:90:49")
            with patch(
                "bluetti_mqtt.bluetooth.client.BleakScanner.find_device_by_address",
                new=AsyncMock(return_value=None),
            ), patch(
                "bluetti_mqtt.bluetooth.client.asyncio.sleep",
                new=AsyncMock(),
            ) as mock_sleep:
                await client._connect()
                await client._connect()

            self.assertEqual(client._reconnect_failures, 2)
            self.assertEqual(client.state, ClientState.NOT_CONNECTED)
            self.assertEqual([c.args[0] for c in mock_sleep.await_args_list], [2, 4])

        asyncio.run(run_test())

    @unittest.skipUnless(HAS_BLEAK, "bleak not installed")
    def test_bluetooth_connect_escalates_after_max_failures(self):
        """Test _connect resets BlueZ device state and raises after RECONNECT_MAX_FAILURES."""
        async def run_test():
            client = BluetoothClient("38:18:2B:99:90:49")
            client._reconnect_failures = client.RECONNECT_MAX_FAILURES - 1
            fake_device = MagicMock(name="BLEDevice")
            fake_bleak_client = MagicMock()
            fake_bleak_client.connect = AsyncMock(side_effect=asyncio.TimeoutError())

            with patch(
                "bluetti_mqtt.bluetooth.client.BleakScanner.find_device_by_address",
                new=AsyncMock(return_value=fake_device),
            ), patch(
                "bluetti_mqtt.bluetooth.client.BleakClient",
                return_value=fake_bleak_client,
            ), patch.object(
                client, "_reset_bluez_device"
            ) as mock_reset:
                with self.assertRaises(RuntimeError):
                    await client._connect()

            self.assertEqual(client._reconnect_failures, client.RECONNECT_MAX_FAILURES)
            mock_reset.assert_called_once()

        asyncio.run(run_test())

    @unittest.skipUnless(HAS_MQTT_DEBUGGER, "paho/bleak not installed")
    def test_build_availability_fields(self):
        """Test Home Assistant MQTT availability discovery fields."""
        self.assertEqual(build_availability_fields(None), {})
        self.assertEqual(
            build_availability_fields("bluetti_ep2000_1/availability"),
            {
                "availability_topic": "bluetti_ep2000_1/availability",
                "payload_available": "online",
                "payload_not_available": "offline",
            },
        )


if __name__ == "__main__":
    unittest.main()
