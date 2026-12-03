import asyncio
import errno
import logging
import struct

from ..link.transport import Transport
from ..link.usb import require_pyusb, usb_backend

log = logging.getLogger("classicsync.palm.usb")

PALM_VENDOR_ID = 0x0830
REQUEST_TYPE_VENDOR_IN_ENDPOINT = 0xC2
GET_NUM_BYTES_AVAILABLE = 1
GET_CONNECTION_INFO = 3
GET_EXT_CONNECTION_INFO = 4
EXT_CONNECTION_INFO_LENGTH = 20
CONNECTION_INFO_LENGTH = 18
BYTES_AVAILABLE_LENGTH = 2
EXT_CONNECTION_ENTRY = struct.Struct("<4sBBH")
CONNECTION_ENTRY = struct.Struct("<BB")
HOTSYNC_CREATOR = b"sync"
HOTSYNC_FUNCTION = 2
DEFAULT_HOTSYNC_PORT = 2
ENDPOINT_IN = 0x80
CONTROL_TIMEOUT_MS = 2000
READ_TIMEOUT_MS = 500
WRITE_TIMEOUT_MS = 10000
READ_SIZE = 4096
POLL_SECONDS = 0.25
READ_RETRIES = 3


def attached_palm():
    try:
        core, _ = require_pyusb()
        return core.find(backend=usb_backend(), idVendor=PALM_VENDOR_ID)
    except Exception as error:
        log.info("USB enumeration unavailable: %s", error)
        return None


def hotsync_palm():
    device = attached_palm()
    if device is None or connection_endpoints(device) is None:
        return None
    return device


async def wait_for_palm(timeout):
    loop = asyncio.get_running_loop()
    deadline = None if timeout is None else loop.time() + timeout
    while True:
        device = await asyncio.to_thread(hotsync_palm)
        if device is not None:
            return device
        if deadline is not None and loop.time() >= deadline:
            raise TimeoutError("no Palm handheld appeared on USB; press the HotSync button on the cradle")
        await asyncio.sleep(POLL_SECONDS)


def hotsync_port(connection_info):
    port_count, different_endpoints = connection_info[0], connection_info[1]
    for index in range(min(port_count, 2)):
        creator, port, endpoints, _ = EXT_CONNECTION_ENTRY.unpack_from(connection_info, 4 + index * EXT_CONNECTION_ENTRY.size)
        if creator[::-1] != HOTSYNC_CREATOR:
            continue
        if different_endpoints and endpoints:
            return endpoints >> 4 | ENDPOINT_IN, endpoints & 0x0F
        return port | ENDPOINT_IN, port
    return None


def basic_hotsync_port(connection_info):
    port_count = struct.unpack_from("<H", connection_info)[0]
    for index in range(min(port_count, (len(connection_info) - 2) // CONNECTION_ENTRY.size)):
        function, port = CONNECTION_ENTRY.unpack_from(connection_info, 2 + index * CONNECTION_ENTRY.size)
        if function == HOTSYNC_FUNCTION:
            return port | ENDPOINT_IN, port
    return None


def endpoint_addresses(device):
    return {endpoint.bEndpointAddress for configuration in device for interface in configuration for endpoint in interface}


def connection_endpoints(device):
    core, _ = require_pyusb()
    for request, length, parse in ((GET_EXT_CONNECTION_INFO, EXT_CONNECTION_INFO_LENGTH, hotsync_port),
                                   (GET_CONNECTION_INFO, CONNECTION_INFO_LENGTH, basic_hotsync_port)):
        try:
            info = bytes(device.ctrl_transfer(REQUEST_TYPE_VENDOR_IN_ENDPOINT, request, 0, 0, length, timeout=CONTROL_TIMEOUT_MS))
        except core.USBError:
            continue
        return parse(info)
    default = DEFAULT_HOTSYNC_PORT | ENDPOINT_IN, DEFAULT_HOTSYNC_PORT
    return default if set(default) <= endpoint_addresses(device) else None


class PalmUsbTransport(Transport):
    def __init__(self, device):
        self.device = device
        self.name = f"usb:{device.idVendor:04x}:{device.idProduct:04x}"
        self.endpoint_in = DEFAULT_HOTSYNC_PORT | ENDPOINT_IN
        self.endpoint_out = DEFAULT_HOTSYNC_PORT
        self.max_packet = 64
        self.pending = []
        self.closed = False

    async def open(self):
        await asyncio.to_thread(self._open)

    def _open(self):
        core, _ = require_pyusb()
        try:
            self.device.set_configuration()
        except core.USBError as error:
            log.info("%s set configuration: %s", self.name, error)
        endpoints = connection_endpoints(self.device)
        if endpoints is None:
            raise ConnectionError(f"{self.name} is not offering a HotSync connection")
        self.endpoint_in, self.endpoint_out = endpoints
        try:
            self.device.ctrl_transfer(REQUEST_TYPE_VENDOR_IN_ENDPOINT, GET_NUM_BYTES_AVAILABLE, 0, self.endpoint_in & 0x0F,
                                      BYTES_AVAILABLE_LENGTH, timeout=CONTROL_TIMEOUT_MS)
        except core.USBError as error:
            log.info("%s bytes available: %s", self.name, error)
        for interface in self.device.get_active_configuration():
            for endpoint in interface:
                if endpoint.bEndpointAddress == self.endpoint_out:
                    self.max_packet = endpoint.wMaxPacketSize
        log.info("%s HotSync port: in %#04x, out %#04x", self.name, self.endpoint_in, self.endpoint_out)

    async def read(self):
        core, _ = require_pyusb()
        stalls = 0
        while not self.closed:
            try:
                return bytes(await asyncio.to_thread(self.device.read, self.endpoint_in, READ_SIZE, READ_TIMEOUT_MS))
            except core.USBTimeoutError:
                continue
            except core.USBError as error:
                if error.errno == errno.EPIPE and stalls < READ_RETRIES:
                    stalls += 1
                    log.info("%s read stalled; clearing the endpoint", self.name)
                    try:
                        await asyncio.to_thread(self.device.clear_halt, self.endpoint_in)
                    except core.USBError as clear_error:
                        log.info("%s clear stall failed: %s", self.name, clear_error)
                        return b""
                    continue
                log.info("%s read failed: %s", self.name, error)
                return b""
        return b""

    def write(self, data):
        self.pending.append(bytes(data))

    async def drain(self):
        transfers, self.pending = self.pending, []
        await asyncio.to_thread(self._write_transfers, transfers)

    def _write_transfers(self, transfers):
        for data in transfers:
            self.device.write(self.endpoint_out, data, timeout=WRITE_TIMEOUT_MS)
            if data and len(data) % self.max_packet == 0:
                self.device.write(self.endpoint_out, b"", timeout=WRITE_TIMEOUT_MS)

    async def close(self):
        self.closed = True
        _, util = require_pyusb()
        await asyncio.to_thread(util.dispose_resources, self.device)
