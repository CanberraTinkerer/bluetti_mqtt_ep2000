"""
Unit tests for bluetti_mqtt.config configuration resolution module.
"""

import json
import os
import tempfile
import unittest
from argparse import Namespace

from bluetti_mqtt.config import (
    load_env_file,
    load_json_config,
    parse_bool,
    parse_schedules,
    resolve_config,
)


class TestConfigResolution(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_parse_bool(self):
        self.assertTrue(parse_bool(True))
        self.assertTrue(parse_bool("true"))
        self.assertTrue(parse_bool("1"))
        self.assertTrue(parse_bool("yes"))
        self.assertFalse(parse_bool("false"))
        self.assertFalse(parse_bool("0"))
        self.assertFalse(parse_bool("no"))

    def test_load_env_file(self):
        env_path = os.path.join(self.temp_dir.name, "test.env")
        with open(env_path, "w", encoding="utf-8") as f:
            f.write("# Comment line\n")
            f.write("BLUETTI_MQTT_BROKER=192.168.1.50\n")
            f.write("BLUETTI_MQTT_PORT=1883\n")
            f.write("BLUETTI_DEBUG=true\n")

        data = load_env_file(env_path)
        self.assertEqual(data["BLUETTI_MQTT_BROKER"], "192.168.1.50")
        self.assertEqual(data["BLUETTI_MQTT_PORT"], "1883")
        self.assertEqual(data["BLUETTI_DEBUG"], "true")

    def test_load_json_config(self):
        json_path = os.path.join(self.temp_dir.name, "test.json")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump({
                "mqtt_broker": "192.168.1.100",
                "mqtt_port": 1883,
                "address": "11:22:33:44:55:66",
                "config": "debugger.json"
            }, f)

        data = load_json_config(json_path)
        self.assertEqual(data["mqtt_broker"], "192.168.1.100")
        self.assertEqual(data["address"], "11:22:33:44:55:66")

    def test_resolve_config_env_file(self):
        env_path = os.path.join(self.temp_dir.name, "test.env")
        with open(env_path, "w", encoding="utf-8") as f:
            f.write("BLUETTI_DEVICE_ADDRESS=AA:BB:CC:DD:EE:FF\n")
            f.write("BLUETTI_REGISTER_CONFIG=debugger-config.json\n")
            f.write("BLUETTI_SCAN_INTERVAL=45\n")
            f.write("BLUETTI_MQTT_BROKER=10.0.0.5\n")

        args = Namespace(
            env_file=env_path,
            service_config=None,
            config=None,
            address=None,
            scan_interval=None,
            mqtt_broker=None,
            mqtt_port=None,
            mqtt_username=None,
            mqtt_password=None,
            slave_switch_delay=None,
            disconnect_on_slave_change=False,
            max_group_size=None,
            force_protocol=None,
            plaintext_slaves=None,
            debug=False,
            no_mqtt=False,
            run_once=False,
        )

        resolved = resolve_config(args)
        self.assertEqual(resolved.address, "AA:BB:CC:DD:EE:FF")
        self.assertEqual(resolved.config, "debugger-config.json")
        self.assertEqual(resolved.scan_interval, 45)
        self.assertEqual(resolved.mqtt_broker, "10.0.0.5")
        self.assertEqual(resolved.mqtt_port, 1883)  # default
        self.assertEqual(resolved.device_id, "1")    # default


    def test_resolve_config_cli_overrides_env_file(self):
        env_path = os.path.join(self.temp_dir.name, "test.env")
        with open(env_path, "w", encoding="utf-8") as f:
            f.write("BLUETTI_DEVICE_ADDRESS=AA:BB:CC:DD:EE:FF\n")
            f.write("BLUETTI_REGISTER_CONFIG=debugger-config.json\n")
            f.write("BLUETTI_SCAN_INTERVAL=45\n")

        args = Namespace(
            env_file=env_path,
            service_config=None,
            config=None,
            address="FF:EE:DD:CC:BB:AA",  # Explicit CLI override
            scan_interval=15,             # Explicit CLI override
            mqtt_broker=None,
            mqtt_port=None,
            mqtt_username=None,
            mqtt_password=None,
            slave_switch_delay=None,
            disconnect_on_slave_change=False,
            max_group_size=None,
            force_protocol=None,
            plaintext_slaves=None,
            debug=False,
            no_mqtt=False,
            run_once=False,
        )

        resolved = resolve_config(args)
        self.assertEqual(resolved.address, "FF:EE:DD:CC:BB:AA")
        self.assertEqual(resolved.scan_interval, 15)

    def test_missing_required_fields_raises_error(self):
        empty_env = os.path.join(self.temp_dir.name, "empty.env")
        with open(empty_env, "w", encoding="utf-8") as f:
            f.write("# empty env\n")

        args = Namespace(
            env_file=empty_env,
            service_config=None,
            config=None,
            address=None,
            scan_interval=None,
            mqtt_broker=None,
            mqtt_port=None,
            mqtt_username=None,
            mqtt_password=None,
            slave_switch_delay=None,
            disconnect_on_slave_change=False,
            max_group_size=None,
            force_protocol=None,
            plaintext_slaves=None,
            debug=False,
            no_mqtt=False,
            run_once=False,
        )

        with self.assertRaises(ValueError):
            resolve_config(args)

    def test_parse_schedules(self):
        self.assertEqual(
            parse_schedules("10:/etc/bluetti-mqtt/realtime.json,900:/etc/bluetti-mqtt/medium.json"),
            [(10, "/etc/bluetti-mqtt/realtime.json"), (900, "/etc/bluetti-mqtt/medium.json")],
        )
        # Windows drive letter preserved (split on first colon only)
        self.assertEqual(
            parse_schedules(r"15:C:\apps\realtime.json"),
            [(15, r"C:\apps\realtime.json")],
        )
        # Fallback to single config + interval
        self.assertEqual(
            parse_schedules(None, default_config="legacy.json", default_interval=30),
            [(30, "legacy.json")],
        )
        with self.assertRaises(ValueError):
            parse_schedules("0:realtime.json")
        with self.assertRaises(ValueError):
            parse_schedules("missing_colon.json")



if __name__ == "__main__":
    unittest.main()
