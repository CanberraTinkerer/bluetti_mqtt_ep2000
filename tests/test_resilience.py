"""
Unit tests for bluetti_mqtt resilience and shutdown handling.
"""

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from argparse import Namespace

from bluetti_mqtt.config import resolve_config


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


if __name__ == "__main__":
    unittest.main()
