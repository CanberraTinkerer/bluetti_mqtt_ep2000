"""
Configuration management for Bluetti Bridge / MQTT Debugger.

Supports loading configuration from:
1. Environment variables (BLUETTI_*)
2. JSON configuration files (--service-config or service-config.json)
3. Key-Value .env files (--env-file or bluetti-bridge.env)
4. Command line argument overrides (highest priority)
"""

import json
import os
from argparse import Namespace
from typing import Any, Dict, Optional


ENV_PREFIX = "BLUETTI_"

PARAM_MAPPINGS = {
    "mqtt_broker": ["BLUETTI_MQTT_BROKER", "mqtt_broker", "mqtt-broker"],
    "mqtt_port": ["BLUETTI_MQTT_PORT", "mqtt_port", "mqtt-port"],
    "mqtt_username": ["BLUETTI_MQTT_USERNAME", "mqtt_username", "mqtt-username"],
    "mqtt_password": ["BLUETTI_MQTT_PASSWORD", "mqtt_password", "mqtt-password"],
    "device_id": ["BLUETTI_DEVICE_ID", "device_id", "device-id"],
    "address": ["BLUETTI_DEVICE_ADDRESS", "address", "device_address"],

    "config": ["BLUETTI_REGISTER_CONFIG", "config", "register_config"],
    "schedules": ["BLUETTI_SCHEDULES", "schedules"],
    "scan_interval": ["BLUETTI_SCAN_INTERVAL", "scan_interval", "scan-interval"],
    "slave_switch_delay": ["BLUETTI_SLAVE_SWITCH_DELAY", "slave_switch_delay", "slave-switch-delay"],
    "disconnect_on_slave_change": ["BLUETTI_DISCONNECT_ON_SLAVE_CHANGE", "disconnect_on_slave_change", "disconnect-on-slave-change"],
    "max_group_size": ["BLUETTI_MAX_GROUP_SIZE", "max_group_size", "max-group-size"],
    "max_gap": ["BLUETTI_MAX_GAP", "max_gap", "max-gap"],
    "force_protocol": ["BLUETTI_FORCE_PROTOCOL", "force_protocol", "force-protocol"],

    "plaintext_slaves": ["BLUETTI_PLAINTEXT_SLAVES", "plaintext_slaves", "plaintext-slaves"],
    "debug": ["BLUETTI_DEBUG", "debug"],
    "no_mqtt": ["BLUETTI_NO_MQTT", "no_mqtt"],
    "run_once": ["BLUETTI_RUN_ONCE", "run_once"]
}


def load_env_file(filepath: str) -> Dict[str, str]:
    """Parse a simple .env file into a dictionary."""
    env_vars = {}
    if not os.path.isfile(filepath):
        raise FileNotFoundError(f"Config environment file not found: {filepath}")

    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip("'\"")
            env_vars[key] = value

    return env_vars


def load_json_config(filepath: str) -> Dict[str, Any]:
    """Parse a JSON configuration file into a dictionary."""
    if not os.path.isfile(filepath):
        raise FileNotFoundError(f"JSON configuration file not found: {filepath}")

    with open(filepath, "r", encoding="utf-8") as f:
        return json.load(f)


def parse_bool(value: Any) -> bool:
    """Safely convert value to boolean."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.lower() in ("true", "1", "yes", "y", "on")
    return False


def parse_schedules(raw_schedules: Any, default_config: Optional[str] = None, default_interval: int = 60):
    """Parse schedule definitions into a list of (interval_seconds, filepath) tuples.

    Accepts:
    - Comma-separated string: "10:/path/realtime.json,900:/path/medium.json"
    - List of strings ("10:/path.json") or dicts ({"interval": 10, "config": "/path.json"})
    Falls back to [(default_interval, default_config)] when raw_schedules is unset.
    """
    if not raw_schedules:
        if default_config:
            return [(int(default_interval), default_config)]
        return []

    items = raw_schedules.split(",") if isinstance(raw_schedules, str) else list(raw_schedules)
    parsed = []
    for item in items:
        if isinstance(item, dict):
            interval = int(item["interval"])
            path = str(item.get("config") or item["path"]).strip()
        else:
            text = str(item).strip()
            if not text:
                continue
            if ":" not in text:
                raise ValueError(f"Invalid schedule entry (expected interval:path): {text!r}")
            interval_str, path = text.split(":", 1)
            interval = int(interval_str.strip())
            path = path.strip()
        if interval <= 0:
            raise ValueError(f"Schedule interval must be > 0 seconds, got {interval} for {path!r}")
        if not path:
            raise ValueError(f"Schedule entry missing file path: {item!r}")
        parsed.append((interval, path))
    return parsed


def resolve_config(args: Namespace) -> Namespace:
    """
    Resolve final configuration by layering:
    1. Default values
    2. File-based config (--service-config or --env-file)
    3. Environment variables
    4. Explicit CLI arguments (highest priority)
    """
    file_config: Dict[str, Any] = {}

    # Load file config if specified
    service_config_path = getattr(args, "service_config", None)
    env_file_path = getattr(args, "env_file", None)

    if service_config_path:
        file_config.update(load_json_config(service_config_path))

    if env_file_path:
        file_config.update(load_env_file(env_file_path))

    # Default file paths if not specified
    if not service_config_path and not env_file_path:
        default_env = "/etc/bluetti-mqtt/bluetti-bridge.env"
        default_json = "/etc/bluetti-mqtt/service-config.json"
        if os.path.isfile(default_env):
            file_config.update(load_env_file(default_env))
        elif os.path.isfile(default_json):
            file_config.update(load_json_config(default_json))

    resolved = {}

    for param, keys in PARAM_MAPPINGS.items():
        val = None

        # 1. Check CLI argument first
        cli_val = getattr(args, param, None)
        if cli_val is not None:
            val = cli_val

        # 2. Check File Config
        if val is None or (isinstance(val, bool) and not val):
            for k in keys:
                if k in file_config:
                    raw_val = file_config[k]
                    if param in ("debug", "no_mqtt", "run_once", "disconnect_on_slave_change"):
                        val = parse_bool(raw_val)
                    elif param in ("mqtt_port", "scan_interval", "max_group_size", "max_gap"):
                        val = int(raw_val)
                    elif param == "slave_switch_delay":
                        val = float(raw_val)
                    else:
                        val = raw_val
                    break

        # 3. Check Environment Variables
        if val is None or (isinstance(val, bool) and not val):
            for k in keys:
                env_val = os.environ.get(k)
                if env_val is not None:
                    if param in ("debug", "no_mqtt", "run_once", "disconnect_on_slave_change"):
                        val = parse_bool(env_val)
                    elif param in ("mqtt_port", "scan_interval", "max_group_size", "max_gap"):
                        val = int(env_val)
                    elif param == "slave_switch_delay":
                        val = float(env_val)
                    else:
                        val = env_val
                    break

        # Apply fallback defaults if still None
        if val is None:
            if param == "device_id":
                val = "1"
            elif param == "mqtt_broker":
                val = "localhost"

            elif param == "mqtt_port":
                val = 1883
            elif param == "scan_interval":
                val = 60
            elif param == "slave_switch_delay":
                val = 0.8
            elif param == "max_group_size":
                val = 250
            elif param == "max_gap":
                val = 20
            elif param in ("debug", "no_mqtt", "run_once", "disconnect_on_slave_change"):
                val = False


        resolved[param] = val

    resolved_args = Namespace(**resolved)
    resolved_args.schedules = parse_schedules(
        resolved_args.schedules,
        default_config=resolved_args.config,
        default_interval=resolved_args.scan_interval,
    )
    if not resolved_args.config and resolved_args.schedules:
        resolved_args.config = resolved_args.schedules[0][1]

    # Validate essential requirements
    if not resolved_args.schedules:
        raise ValueError("Missing required configuration: register JSON file(s) (pass via CLI 'config', BLUETTI_REGISTER_CONFIG, or BLUETTI_SCHEDULES)")
    if not resolved_args.address:
        raise ValueError("Missing required configuration: device MAC address (pass via CLI 'address', file, or BLUETTI_DEVICE_ADDRESS)")

    return resolved_args
