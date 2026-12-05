import asyncio
import binascii
import struct

import pytest

from classicsync.link.transport import Transport
from classicsync.palm import DlpClient, PadpError, PadpLink
from classicsync.palm import serial
from classicsync.palm.serial import (CMP, CMP_CHANGE_BAUD, CMP_INIT, CMP_LONG_FORM, CMP_WAKEUP, PADP_ACK, PADP_DATA,
                                     PADP_FIRST, PADP_LAST, PADP_LONG_FORM, PADP_MEMORY_ERROR, SlpReader, padp_fragment,
                                     parse_padp, slp_packet)
from test_palm import M500_SYS_INFO, M500_USER_INFO

HANDHELD_FRAGMENT = 256


def wakeup(baud=115200, flags=0):
    return CMP.pack(CMP_WAKEUP, flags, 1, 2, 0, baud)


class FakeSerialHandheld(Transport):
    def __init__(self, replies, wakeup_message=None, unacknowledged=(), ack_flags=0):
        self.replies = replies
        self.incoming = asyncio.Queue()
        self.reader = SlpReader()
        self.messages = []
        self.acks = []
        self.bauds = []
        self.flow_control = []
        self.unacknowledged = set(unacknowledged)
        self.ack_flags = ack_flags
        self.partial = b""
        self.long_form = False
        self.send_message(0xFF, wakeup_message or wakeup())

    def send_message(self, xid, payload):
        long_form = PADP_LONG_FORM if self.long_form else 0
        for offset in range(0, max(len(payload), 1), HANDHELD_FRAGMENT):
            chunk = payload[offset:offset + HANDHELD_FRAGMENT]
            last = offset + len(chunk) >= len(payload)
            flags = (PADP_FIRST if offset == 0 else 0) | (PADP_LAST if last else 0) | long_form
            self.incoming.put_nowait(slp_packet(xid, padp_fragment(PADP_DATA, flags, len(payload) if offset == 0 else offset, chunk)))

    async def read(self):
        return await self.incoming.get()

    def write(self, data):
        self.reader.feed(data)

    async def drain(self):
        for xid, data in list(self.reader.packets()):
            kind, flags, size, chunk = parse_padp(data)
            if kind == PADP_ACK:
                self.acks.append((xid, size))
                continue
            if kind != PADP_DATA:
                continue
            if (xid, size) in self.unacknowledged:
                self.unacknowledged.discard((xid, size))
                continue
            self.incoming.put_nowait(slp_packet(xid, padp_fragment(PADP_ACK, flags | self.ack_flags, size)))
            if flags & PADP_FIRST:
                self.partial = b""
            self.partial += chunk
            if flags & PADP_LAST:
                self.respond(xid, self.partial)

    def respond(self, xid, message):
        self.messages.append(message)
        if message[0] == CMP_INIT:
            self.long_form = bool(message[1] & CMP_LONG_FORM)
            return
        reply = self.replies[message[0]]
        self.send_message(xid, reply(message) if callable(reply) else reply)

    async def set_baud(self, baud):
        self.bauds.append(baud)

    async def set_flow_control(self, active):
        self.flow_control.append(active)


def serial_replies():
    return {0x12: M500_SYS_INFO, 0x10: M500_USER_INFO, 0x2F: bytes.fromhex("af000000")}


def test_slp_packet_matches_the_companion_layout():
    packet = slp_packet(0x11, b"\x01\xc0\x00\x02ab")
    assert packet[:10] == bytes.fromhex("beefed030302000611b9")
    assert packet[-2:] == struct.pack(">H", binascii.crc_hqx(packet[:-2], 0))


def test_reader_resynchronises_after_noise_and_bad_crc():
    good = slp_packet(1, b"\x02\xc0\x00\x04")
    damaged = bytearray(slp_packet(2, b"\x01\xc0\x00\x01x"))
    damaged[-1] ^= 0xFF
    reader = SlpReader()
    reader.feed(b"\x00\xbe\xef" + bytes(damaged) + good[:5])
    assert list(reader.packets()) == []
    reader.feed(good[5:])
    assert list(reader.packets()) == [(1, b"\x02\xc0\x00\x04")]


def test_cmp_switches_to_the_handhelds_speed(run):
    async def scenario():
        handheld = FakeSerialHandheld(serial_replies())
        link = PadpLink(handheld)
        await link.accept()
        system = await DlpClient(link).read_sys_info()
        return handheld, system

    handheld, system = run(scenario)
    assert handheld.messages[0] == CMP.pack(CMP_INIT, CMP_CHANGE_BAUD, 1, 2, 0, 115200)
    assert handheld.bauds == [115200]
    assert handheld.flow_control == [True]
    assert system.dlp_version == (1, 2)


def test_cmp_keeps_a_slower_requested_speed_and_long_form(run):
    async def scenario():
        handheld = FakeSerialHandheld(serial_replies(), wakeup(57600, CMP_LONG_FORM))
        link = PadpLink(handheld, 19200)
        await link.accept()
        await DlpClient(link).read_user_info()
        return handheld, link

    handheld, link = run(scenario)
    assert handheld.messages[0] == CMP.pack(CMP_INIT, CMP_CHANGE_BAUD | CMP_LONG_FORM, 1, 2, 0, 19200)
    assert handheld.bauds == [19200]
    assert handheld.flow_control == [False]
    assert link.long_form


def test_large_messages_are_fragmented_both_ways(run):
    payload = bytes(range(256)) * 12

    async def scenario():
        handheld = FakeSerialHandheld({0x7F: lambda message: message})
        link = PadpLink(handheld)
        await link.accept()
        return handheld, await link.request(b"\x7f" + payload)

    handheld, reply = run(scenario)
    assert reply == b"\x7f" + payload
    assert handheld.messages[-1] == b"\x7f" + payload
    assert {size for xid, size in handheld.acks if xid == 2} == {len(payload) + 1, 256, 512, 768, 1024, 1280, 1536, 1792,
                                                                    2048, 2304, 2560, 2816, 3072}


def test_lost_fragment_is_sent_again(run, monkeypatch):
    monkeypatch.setattr(serial, "ACK_SECONDS", 0.05)

    async def scenario():
        handheld = FakeSerialHandheld(serial_replies(), unacknowledged={(2, 8)})
        link = PadpLink(handheld)
        await link.accept()
        await DlpClient(link).read_sys_info()
        return handheld

    handheld = run(scenario)
    assert handheld.messages[-1][0] == 0x12


def test_memory_error_in_an_ack_is_an_error(run):
    async def scenario():
        handheld = FakeSerialHandheld(serial_replies())
        link = PadpLink(handheld)
        await link.accept()
        handheld.ack_flags = PADP_MEMORY_ERROR
        await DlpClient(link).read_sys_info()

    with pytest.raises(PadpError):
        run(scenario)
