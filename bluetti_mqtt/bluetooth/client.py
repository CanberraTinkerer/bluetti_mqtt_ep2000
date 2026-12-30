import asyncio
from enum import Enum, auto, unique
import logging
import subprocess
from typing import Callable, Optional, Union
from bleak import BleakClient, BleakError, BleakScanner
from bluetti_mqtt.core import DeviceCommand
from .exc import BadConnectionError, ModbusError, ParseError


@unique
class ClientState(Enum):
    NOT_CONNECTED = auto()
    CONNECTED = auto()
    READY = auto()
    PERFORMING_COMMAND = auto()
    COMMAND_ERROR_WAIT = auto()
    DISCONNECTING = auto()


class BluetoothClient:
    RESPONSE_TIMEOUT = 3
    CONNECT_TIMEOUT = 20
    SCAN_TIMEOUT = 10
    RECONNECT_BACKOFF_INITIAL = 2
    RECONNECT_BACKOFF_MAX = 30
    RECONNECT_MAX_FAILURES = 10
    # Standard Bluetti BLE characteristics (FF00 service)
    SERVICE_UUID = '0000ff00-0000-1000-8000-00805f9b34fb'
    WRITE_UUID = '0000ff02-0000-1000-8000-00805f9b34fb'
    NOTIFY_UUID = '0000ff01-0000-1000-8000-00805f9b34fb'
    DEVICE_NAME_UUID = '00002a00-0000-1000-8000-00805f9b34fb'

    name: Union[str, None]
    current_command: DeviceCommand
    notify_future: asyncio.Future
    notify_response: bytearray

    def __init__(
        self,
        address: str,
        response_timeout: float = None,
        debug_logging: bool = False,
        device_name: str = None,
        on_state_change: Optional[Callable[[bool], None]] = None,
    ):
        self.address = address
        self.response_timeout = response_timeout or self.RESPONSE_TIMEOUT
        self.debug_logging = debug_logging
        self.device_name = device_name
        self.on_state_change = on_state_change
        self.state = ClientState.NOT_CONNECTED
        self._last_reported_ready = False
        self._reconnect_failures = 0
        self.name = None
        self.client = BleakClient(self.address)
        self.command_queue = asyncio.Queue()
        self.notify_future = None
        self.loop = asyncio.get_running_loop()

        # Set logging level based on debug flag
        if self.debug_logging:
            logging.getLogger().setLevel(logging.DEBUG)

    def _notify_availability(self, ready: bool):
        if ready == self._last_reported_ready:
            return
        self._last_reported_ready = ready
        if self.on_state_change:
            try:
                self.on_state_change(ready)
            except Exception as e:
                logging.warning(f'Error in on_state_change callback for {self.address}: {e}')

    def _set_state(self, new_state: ClientState):
        self.state = new_state
        if new_state == ClientState.READY:
            self._notify_availability(True)
        elif new_state in (ClientState.DISCONNECTING, ClientState.NOT_CONNECTED):
            self._notify_availability(False)

    @property
    def is_ready(self):
        return self.state == ClientState.READY or self.state == ClientState.PERFORMING_COMMAND

    async def perform(self, cmd: DeviceCommand):
        future = self.loop.create_future()
        await self.command_queue.put((cmd, future))
        return future

    async def perform_with_fallback(self, cmd: DeviceCommand, device_protocol: str = "v2"):
        """Perform command with protocol fallback logic.

        If device_protocol == "v1": treat all reads/writes as plaintext.
        If device_protocol == "v2": try V2 first, then try V1 on timeout.
        """
        from bluetti_mqtt.mqtt_debugger import ReadHoldingRegisters, WriteSingleRegister
        from bluetti_mqtt.mqtt_debugger import ReadHoldingRegistersV2, WriteSingleRegisterV2

        def convert_to_v1(original_cmd: DeviceCommand):
            if isinstance(original_cmd, ReadHoldingRegistersV2):
                return ReadHoldingRegisters(original_cmd.starting_address, original_cmd.quantity, original_cmd.slave_id)
            if isinstance(original_cmd, WriteSingleRegisterV2):
                return WriteSingleRegister(original_cmd.address, original_cmd.value, original_cmd.slave_id)
            return original_cmd

        # If forced v1, convert and execute directly
        if device_protocol == "v1":
            v1_cmd = convert_to_v1(cmd)
            return await self.perform(v1_cmd)

        # Normal v2 behavior: try original cmd first
        try:
            return await self.perform(cmd)
        except BadConnectionError as e:
            if "too many retries" not in str(e):
                raise

            logging.info(f"V2 command failed for {self.address} (too many retries), trying V1 fallback")
            v1_cmd = convert_to_v1(cmd)

            try:
                logging.info(f"Attempting V1 fallback for {self.address}")
                return await self.perform(v1_cmd)
            except Exception:
                logging.error(f"V1 fallback also failed for {self.address}")
                raise e

    async def run(self):
        try:
            while True:
                if self.state == ClientState.NOT_CONNECTED:
                    await self._connect()
                elif self.state == ClientState.CONNECTED:
                    if not self.name:
                        await self._get_name()
                    else:
                        await self._start_listening()
                elif self.state == ClientState.READY:
                    await self._perform_command()
                elif self.state == ClientState.DISCONNECTING:
                    await self._disconnect()
                else:
                    logging.warn(f'Unexpected current state {self.state}')
                    self.state = ClientState.NOT_CONNECTED
        finally:
            self._notify_availability(False)
            # Ensure that we disconnect
            if self.client:
                try:
                    await asyncio.wait_for(self.client.disconnect(), timeout=5)
                except Exception as e:
                    logging.debug(f'Ignoring disconnect error during shutdown for {self.address}: {e}')

    async def _connect(self):
        """Establish connection to the bluetooth device with active scan and bounded timeout."""
        try:
            device = await asyncio.wait_for(
                BleakScanner.find_device_by_address(self.address, timeout=self.SCAN_TIMEOUT),
                timeout=self.SCAN_TIMEOUT + 5,
            )
            if device is None:
                raise BleakError(f'Device {self.address} not found during BLE scan')

            self.client = BleakClient(device)
            await asyncio.wait_for(self.client.connect(), timeout=self.CONNECT_TIMEOUT)
            self._reconnect_failures = 0
            self._set_state(ClientState.CONNECTED)
            logging.info(f'Connected to device: {self.address}')
        except (BleakError, EOFError, asyncio.TimeoutError, OSError) as e:
            self._reconnect_failures += 1
            if self._reconnect_failures >= self.RECONNECT_MAX_FAILURES:
                logging.error(
                    f'Failed to connect to {self.address} after {self._reconnect_failures} consecutive attempts '
                    f'(last error: {e!r}); resetting BlueZ device state and exiting for restart'
                )
                self._reset_bluez_device()
                raise RuntimeError(
                    f'Unable to connect to {self.address} after {self._reconnect_failures} consecutive attempts'
                ) from e
            delay = min(
                self.RECONNECT_BACKOFF_INITIAL * (2 ** min(self._reconnect_failures - 1, 4)),
                self.RECONNECT_BACKOFF_MAX,
            )
            logging.warning(
                f'Error connecting to device {self.address} (attempt {self._reconnect_failures}): '
                f'{e!r} - retrying in {delay}s'
            )
            await asyncio.sleep(delay)

    def _reset_bluez_device(self):
        """Best-effort cleanup of stale BlueZ device state before service restart."""
        for subcmd in ('disconnect', 'remove'):
            try:
                subprocess.run(
                    ['bluetoothctl', subcmd, self.address],
                    timeout=5,
                    check=False,
                    capture_output=True,
                )
            except Exception as err:
                logging.debug(f'bluetoothctl {subcmd} {self.address} ignored: {err}')

    async def _get_name(self):
        """Get device name, which can be parsed for type"""
        try:
            name = await asyncio.wait_for(
                self.client.read_gatt_char(self.DEVICE_NAME_UUID),
                timeout=self.CONNECT_TIMEOUT,
            )
            self.name = name.decode('ascii')
            logging.info(f'Device {self.address} has name: {self.name}')
        except (BleakError, asyncio.TimeoutError):
            logging.exception(f'Error retrieving device name {self.address}:')
            self._set_state(ClientState.DISCONNECTING)

    async def _start_listening(self):
        """Register for command response notifications"""
        try:
            await asyncio.wait_for(
                self.client.start_notify(self.NOTIFY_UUID, self._notification_handler),
                timeout=self.CONNECT_TIMEOUT,
            )
            self._set_state(ClientState.READY)
        except (BleakError, asyncio.TimeoutError):
            self._set_state(ClientState.DISCONNECTING)


    async def _perform_command(self):
        cmd, cmd_future = await self.command_queue.get()
        retries = 0
        while retries < 5:
            try:
                # Prepare to make request
                self.state = ClientState.PERFORMING_COMMAND
                self.current_command = cmd
                self.notify_future = self.loop.create_future()
                self.notify_response = bytearray()

                # Log command being sent
                cmd_bytes = bytes(self.current_command)
                is_v2 = len(cmd_bytes) > 2 and cmd_bytes[0] == 0x00 and cmd_bytes[1] == 0x17
                proto = "V2 Encrypted" if is_v2 else "Plaintext"
                logging.debug(f'Sending {proto} command to {self.address}: {cmd_bytes.hex()} (attempt {retries + 1}/5)')

                # Make request
                await self.client.write_gatt_char(
                    self.WRITE_UUID,
                    cmd_bytes)

                # Wait for response
                logging.debug(f'Waiting for response from {self.address} (timeout: {self.response_timeout}s)')
                res = await asyncio.wait_for(
                    self.notify_future,
                    timeout=self.response_timeout)

                logging.debug(f'Received response from {self.address}: {res.hex()}')
                if cmd_future:
                    cmd_future.set_result(res)

                # Success!
                self.state = ClientState.READY
                break
            except ParseError as e:
                logging.warning(f'ParseError on attempt {retries + 1}/5 for {self.address}: {e}. Response so far: {self.notify_response.hex() if self.notify_response else "None"}')
                # For safety, wait the full timeout before retrying again
                self.state = ClientState.COMMAND_ERROR_WAIT
                retries += 1
                await asyncio.sleep(self.response_timeout)
            except asyncio.TimeoutError:
                logging.warning(f'Timeout on attempt {retries + 1}/5 for {self.address}: No response within {self.response_timeout}s')
                self.state = ClientState.COMMAND_ERROR_WAIT
                retries += 1
            except ModbusError as err:
                logging.debug(f'ModbusError for {self.address}: {err}')
                if cmd_future:
                    cmd_future.set_exception(err)

                # Don't retry
                self.state = ClientState.READY
                break
            except (BleakError, EOFError, BadConnectionError) as err:
                logging.error(f'Connection error for {self.address}: {err}')
                if cmd_future:
                    cmd_future.set_exception(err)

                self._set_state(ClientState.DISCONNECTING)
                break

        if retries == 5:
            logging.error(f'Command failed after 5 retries for {self.address}: {bytes(cmd).hex()}')
            err = BadConnectionError('too many retries')
            if cmd_future:
                cmd_future.set_exception(err)
            self._set_state(ClientState.DISCONNECTING)

        self.command_queue.task_done()

    async def _disconnect(self):
        self._set_state(ClientState.DISCONNECTING)
        try:
            await asyncio.wait_for(self.client.disconnect(), timeout=10)
        except Exception as e:
            logging.warning(f'Error disconnecting from {self.address}: {e}')
        logging.warning(f'Delayed reconnect to {self.address} after error')
        await asyncio.sleep(5)
        self._set_state(ClientState.NOT_CONNECTED)

    def _notification_handler(self, _sender: int, data: bytearray):
        # Ignore notifications we don't expect
        if not self.notify_future or self.notify_future.done():
            logging.debug(f'Ignoring unexpected notification from {self.address}: {data.hex()}')
            return

        # If something went wrong, we might get weird data.
        if data == b'AT+NAME?\r' or data == b'AT+ADV?\r':
            logging.warning(f'Received AT+ command response from {self.address}: {data}')
            err = BadConnectionError('Got AT+ notification')
            self.notify_future.set_exception(err)
            return

        # Save data
        self.notify_response.extend(data)
        logging.debug(f'Received notification chunk from {self.address}: {data.hex()} (total so far: {len(self.notify_response)}/{self.current_command.response_size()} bytes)')

        if len(self.notify_response) == self.current_command.response_size():
            if self.current_command.is_valid_response(self.notify_response):
                logging.debug(f'Valid complete response received from {self.address}')
                self.notify_future.set_result(self.notify_response)
            else:
                logging.warning(f'Invalid checksum for response from {self.address}: {self.notify_response.hex()}')
                self.notify_future.set_exception(ParseError('Failed checksum'))
        elif self.current_command.is_exception_response(self.notify_response):
            # We got a MODBUS command exception
            msg = f'MODBUS Exception {self.current_command}: {self.notify_response[2]}'
            logging.warning(f'{msg} from {self.address}')
            self.notify_future.set_exception(ModbusError(msg))
