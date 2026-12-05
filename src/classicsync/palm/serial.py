import asyncio
import binascii
import logging
import struct

log = logging.getLogger("classicsync.palm.serial")

SLP_SIGNATURE = b"\xbe\xef\xed"
SLP_HEADER = struct.Struct(">3sBBBHBB")
SLP_CRC = struct.Struct(">H")
SLP_SOCKET_DLP = 3
SLP_TYPE_PADP = 2
SLP_MAX_DATA = 0x406

PADP_HEADER = struct.Struct(">BBH")
PADP_LONG_HEADER = struct.Struct(">BBI")
PADP_DATA = 1
PADP_ACK = 2
PADP_TICKLE = 4
PADP_ABORT = 8
PADP_FIRST = 0x80
PADP_LAST = 0x40
PADP_MEMORY_ERROR = 0x20
PADP_LONG_FORM = 0x10
FRAGMENT_SIZE = 1024
MAX_XID = 0xFE

CMP = struct.Struct(">BBBBHI")
CMP_WAKEUP = 1
CMP_INIT = 2
CMP_CHANGE_BAUD = 0x80
CMP_LONG_FORM = 0x10

LISTEN_BAUD = 9600
MAX_BAUD = 115200
FLOW_CONTROL_ABOVE = 19200
BAUD_SWITCH_SECONDS = 0.1
ACK_SECONDS = 5
SEND_ATTEMPTS = 12
TICKLE_SECONDS = 10
RECEIVE_SECONDS = 90


class PadpError(ConnectionError):
    pass


def slp_packet(xid, data):
    header = SLP_HEADER.pack(SLP_SIGNATURE, SLP_SOCKET_DLP, SLP_SOCKET_DLP, SLP_TYPE_PADP, len(data), xid, 0)
    header = header[:-1] + bytes([sum(header[:-1]) & 0xFF])
    return header + data + SLP_CRC.pack(binascii.crc_hqx(header + data, 0))


def padp_fragment(kind, flags, size, data=b""):
    if flags & PADP_LONG_FORM:
        return PADP_LONG_HEADER.pack(kind, flags, size) + data
    return PADP_HEADER.pack(kind, flags, size) + data


def parse_padp(data):
    if len(data) < PADP_HEADER.size:
        return None
    kind, flags = data[0], data[1]
    header = PADP_LONG_HEADER if flags & PADP_LONG_FORM else PADP_HEADER
    if len(data) < header.size:
        return None
    _kind, _flags, size = header.unpack_from(data)
    return kind, flags, size, data[header.size:]


class SlpReader:
    def __init__(self):
        self.buffer = b""

    def feed(self, data):
        self.buffer += data

    def packets(self):
        while True:
            start = self.buffer.find(SLP_SIGNATURE)
            if start < 0:
                self.buffer = self.buffer[-(len(SLP_SIGNATURE) - 1):]
                return
            self.buffer = self.buffer[start:]
            if len(self.buffer) < SLP_HEADER.size:
                return
            _signature, _destination, _source, kind, length, xid, checksum = SLP_HEADER.unpack_from(self.buffer)
            if checksum != sum(self.buffer[:SLP_HEADER.size - 1]) & 0xFF or length > SLP_MAX_DATA:
                self.buffer = self.buffer[1:]
                continue
            end = SLP_HEADER.size + length
            if len(self.buffer) < end + SLP_CRC.size:
                return
            packet, crc = self.buffer[:end], SLP_CRC.unpack_from(self.buffer, end)[0]
            if crc != binascii.crc_hqx(packet, 0):
                log.info("SLP packet with a bad CRC dropped")
                self.buffer = self.buffer[1:]
                continue
            self.buffer = self.buffer[end + SLP_CRC.size:]
            if kind == SLP_TYPE_PADP:
                yield xid, packet[SLP_HEADER.size:]


class PadpLink:
    def __init__(self, transport, baud=None):
        self.transport = transport
        self.requested_baud = baud
        self.reader = SlpReader()
        self.packets = []
        self.held = []
        self.xid = 0
        self.long_form = False

    def _next_xid(self):
        self.xid = self.xid % MAX_XID + 1
        return self.xid

    def _write(self, xid, data):
        self.transport.write(slp_packet(xid, data))

    async def _packet(self, timeout):
        if self.held:
            return self.held.pop(0)
        while True:
            while not self.packets:
                data = await asyncio.wait_for(self.transport.read(), timeout)
                if not data:
                    raise PadpError("the handheld closed the connection")
                self.reader.feed(data)
                self.packets.extend(self.reader.packets())
            xid, data = self.packets.pop(0)
            fragment = parse_padp(data)
            if fragment is None:
                continue
            if fragment[0] == PADP_ABORT:
                raise PadpError("the handheld cancelled the HotSync")
            return (xid,) + fragment

    async def _acknowledge(self, xid, flags, size):
        self._write(xid, padp_fragment(PADP_ACK, flags, size))
        await self.transport.drain()

    async def _send_fragment(self, xid, flags, size, data, last):
        loop = asyncio.get_running_loop()
        for attempt in range(SEND_ATTEMPTS):
            self._write(xid, padp_fragment(PADP_DATA, flags, size, data))
            await self.transport.drain()
            deadline = loop.time() + ACK_SECONDS
            while (remaining := deadline - loop.time()) > 0:
                try:
                    packet = await self._packet(remaining)
                except asyncio.TimeoutError:
                    break
                packet_xid, kind, packet_flags, packet_size, _data = packet
                if kind == PADP_ACK and packet_xid == xid and packet_size == size:
                    if packet_flags & PADP_MEMORY_ERROR:
                        raise PadpError("the handheld is out of memory")
                    return
                if kind == PADP_DATA and packet_xid == xid:
                    self.held.append(packet)
                    return
                if kind == PADP_DATA:
                    await self._acknowledge(packet_xid, packet_flags, packet_size)
            log.info("no acknowledgement for transaction %d, attempt %d", xid, attempt + 1)
        if not last:
            raise PadpError("the handheld stopped responding")

    async def send(self, payload, xid=None):
        if xid is None:
            xid = self._next_xid()
        long_form = PADP_LONG_FORM if self.long_form else 0
        offset = 0
        while True:
            chunk = payload[offset:offset + FRAGMENT_SIZE]
            last = offset + len(chunk) >= len(payload)
            flags = (PADP_FIRST if offset == 0 else 0) | (PADP_LAST if last else 0) | long_form
            await self._send_fragment(xid, flags, len(payload) if offset == 0 else offset, chunk, last)
            offset += len(chunk)
            if last:
                return xid

    async def receive(self, xid=None, timeout=RECEIVE_SECONDS, tickle=True):
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        message = None
        message_xid = None
        total = 0
        while True:
            wait = None if deadline is None else deadline - loop.time()
            if tickle:
                wait = TICKLE_SECONDS if wait is None else min(wait, TICKLE_SECONDS)
            if wait is not None and wait <= 0:
                raise PadpError("the handheld stopped responding")
            try:
                packet_xid, kind, flags, size, data = await self._packet(wait)
            except asyncio.TimeoutError:
                if deadline is not None and loop.time() >= deadline:
                    raise PadpError("the handheld stopped responding") from None
                self._write(self.xid, padp_fragment(PADP_TICKLE, PADP_FIRST | PADP_LAST, 0))
                await self.transport.drain()
                continue
            if kind == PADP_TICKLE:
                if deadline is not None:
                    deadline = loop.time() + timeout
                continue
            if kind != PADP_DATA:
                continue
            await self._acknowledge(packet_xid, flags, size)
            if xid is not None and packet_xid != xid:
                continue
            if flags & PADP_FIRST:
                message, message_xid, total = b"", packet_xid, size
            elif message is None or packet_xid != message_xid or size < len(message):
                continue
            elif size > len(message):
                raise PadpError(f"fragment at {size} after {len(message)} bytes")
            message += data
            if len(message) >= total:
                return message_xid, message[:total]

    async def request(self, payload):
        xid = await self.send(payload)
        _xid, reply = await self.receive(xid)
        return reply

    async def read_data(self, count):
        data = b""
        while len(data) < count:
            _xid, payload = await self.receive()
            data += payload
        return data

    async def write_data(self, payload):
        await self.send(payload)
        _xid, reply = await self.receive()
        return reply

    async def accept(self, timeout=None):
        while True:
            _xid, wakeup = await self.receive(timeout=timeout, tickle=False)
            if len(wakeup) == CMP.size and wakeup[0] == CMP_WAKEUP:
                break
        _kind, flags, major, minor, _reserved, handheld_baud = CMP.unpack(wakeup)
        baud = min(self.requested_baud or handheld_baud, handheld_baud or LISTEN_BAUD, MAX_BAUD)
        long_form = CMP_LONG_FORM if flags & CMP_LONG_FORM else 0
        log.info("CMP wakeup %d.%d, handheld up to %d baud; switching to %d", major, minor, handheld_baud, baud)
        await self.send(CMP.pack(CMP_INIT, CMP_CHANGE_BAUD | long_form, major, minor, 0, baud))
        self.long_form = bool(long_form)
        await asyncio.sleep(BAUD_SWITCH_SECONDS)
        await self.transport.set_baud(baud)
        await self.transport.set_flow_control(baud > FLOW_CONTROL_ABOVE)
        return wakeup
