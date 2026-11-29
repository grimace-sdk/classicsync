import asyncio
import struct

from test_dccm import build_block

from classicsync.connection import dccm
from classicsync.connection.dccm import KEEPALIVE, STATUS_NO_PARTNERSHIP
from classicsync.connection.network import NetworkDesktop


async def announce(port, block):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(struct.pack("<I", 0) + struct.pack("<I", len(block)) + block)
    await writer.drain()
    return reader, writer


def test_network_device_announces_and_reaches_rapi_through_the_override(run, monkeypatch):
    monkeypatch.setattr(dccm, "KEEPALIVE_INTERVAL", 0.05)
    monkeypatch.setattr(dccm, "KEEPALIVE_RESPONSE_WAIT", 0.5)

    async def scenario():
        async def rapi_server(reader, writer):
            writer.write(b"rapi here")
            await writer.drain()
            writer.close()
        rapi = await asyncio.start_server(rapi_server, "127.0.0.1", 0)
        rapi_port = rapi.sockets[0].getsockname()[1]
        desktop = NetworkDesktop(host="127.0.0.1", port=0, rapi_address=f"127.0.0.1:{rapi_port}", status_port=0)
        await desktop.start()
        reader, writer = await announce(desktop.listening_port(), build_block(name="Jornada720"))
        device = await desktop.wait_for_device(5)
        assert device.info.name == "Jornada720" and device.address == "127.0.0.1"
        assert await reader.readexactly(4) == struct.pack("<I", KEEPALIVE)
        writer.write(struct.pack("<I", KEEPALIVE))
        await writer.drain()
        connection = await desktop.connect_rapi_socket()
        assert await connection.readexactly(9) == b"rapi here"
        connection.close()
        writer.close()
        await asyncio.wait_for(desktop.link.finished, 5)
        assert desktop.device is None
        await desktop.close()
        rapi.close()
    run(scenario)


def test_unpartnered_network_device_is_refused_with_its_status(run):
    async def refuse(announcement):
        return STATUS_NO_PARTNERSHIP

    async def scenario():
        desktop = NetworkDesktop(host="127.0.0.1", port=0, partnership_policy=refuse, status_port=0)
        await desktop.start()
        reader, writer = await announce(desktop.listening_port(), build_block(flags=1))
        assert struct.unpack("<I", await asyncio.wait_for(reader.readexactly(4), 5))[0] == STATUS_NO_PARTNERSHIP
        assert await reader.read() == b""
        assert desktop.device is None
        writer.close()
        await desktop.close()
    run(scenario)


def test_status_channel_sends_the_original_message_sequence(run):
    from classicsync.connection.status_channel import StatusChannel

    async def scenario():
        channel = StatusChannel("127.0.0.1", 0)
        await channel.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", channel.listening_port())
        assert await channel.wait_for_device(5)
        await channel.started()
        await channel.text("Checking Contacts...")
        await channel.finished("Up-to-date.")
        text = "Checking Contacts...\0".encode("utf-16-le")
        final = "Up-to-date.\0".encode("utf-16-le")
        expected = (struct.pack("<I", 0x005A0000) + struct.pack("<I", 0x00010000 | len(text)) + text + struct.pack("<I", 0x005B0000)
                    + struct.pack("<I", 0x00010000 | len(final)) + final)
        assert await asyncio.wait_for(reader.readexactly(len(expected)), 5) == expected
        writer.close()
        channel.close()
    run(scenario)


def test_status_channel_progress_sets_range_then_position(run):
    from classicsync.connection.status_channel import StatusChannel

    async def scenario():
        channel = StatusChannel("127.0.0.1", 0)
        await channel.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", channel.listening_port())
        assert await channel.wait_for_device(5)
        await channel.progress(3, 10)
        assert await reader.readexactly(12) == struct.pack("<III", 0x005C0000, 10 << 16, 0x005D0003)
        writer.close()
        channel.close()
    run(scenario)


def test_status_channel_passes_on_the_device_requests(run):
    from classicsync.connection.status_channel import REQUEST_CLOSED, REQUEST_SYNC, StatusChannel

    async def scenario():
        channel = StatusChannel("127.0.0.1", 0)
        await channel.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", channel.listening_port())
        assert await channel.wait_for_device(5)
        writer.write(struct.pack("<II", REQUEST_SYNC, REQUEST_CLOSED))
        await writer.drain()
        assert await asyncio.wait_for(channel.next_request(), 5) == REQUEST_SYNC
        assert await asyncio.wait_for(channel.next_request(), 5) == REQUEST_CLOSED
        writer.close()
        channel.close()
    run(scenario)


def test_ce3_devices_get_the_up_to_date_token():
    from classicsync.connection.status_channel import up_to_date_text

    assert up_to_date_text(2) == "Up-to-date."
    assert up_to_date_text(3) == "$UPTODATE$"


def test_status_requests_survive_the_device_reopening_its_window(run):
    from classicsync.connection.status_channel import REQUEST_CLOSED, REQUEST_SYNC, StatusChannel

    async def scenario():
        channel = StatusChannel("127.0.0.1", 0)
        await channel.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", channel.listening_port())
        writer.write(struct.pack("<I", REQUEST_CLOSED))
        await writer.drain()
        assert await asyncio.wait_for(channel.next_request(), 5) == REQUEST_CLOSED
        waiting = asyncio.create_task(channel.next_request())
        reader, writer = await asyncio.open_connection("127.0.0.1", channel.listening_port())
        writer.write(struct.pack("<I", REQUEST_SYNC))
        await writer.drain()
        assert await asyncio.wait_for(waiting, 5) == REQUEST_SYNC
        writer.close()
        channel.close()
    run(scenario)


def test_network_device_slow_to_answer_a_keepalive_stays_connected(run, monkeypatch):
    monkeypatch.setattr(dccm, "KEEPALIVE_INTERVAL", 0.05)
    monkeypatch.setattr(dccm, "KEEPALIVE_RESPONSE_WAIT", 0.1)
    monkeypatch.setattr(dccm, "KEEPALIVE_GRACE", 5.0)

    async def scenario():
        desktop = NetworkDesktop(host="127.0.0.1", port=0, status_port=0)
        await desktop.start()
        reader, writer = await announce(desktop.listening_port(), build_block(name="Pocket_PC"))
        device = await desktop.wait_for_device(5)
        assert await reader.readexactly(4) == struct.pack("<I", KEEPALIVE)
        await asyncio.sleep(0.5)
        writer.write(struct.pack("<I", KEEPALIVE))
        await writer.drain()
        assert await asyncio.wait_for(reader.readexactly(4), 5) == struct.pack("<I", KEEPALIVE)
        assert not device.lost and desktop.device is device
        writer.close()
        await asyncio.wait_for(desktop.link.finished, 5)
        await desktop.close()
    run(scenario)


def test_device_rapi_mapping_picks_the_address_by_name_or_partner_id():
    from classicsync.connection.dccm import DeviceInfo
    from classicsync.connection.network import device_rapi_address, parse_device_rapi

    entries = parse_device_rapi("Jornada720=127.0.0.1:1990, 795055499=127.0.0.1:1991")
    assert device_rapi_address(entries, DeviceInfo(name="jornada720")) == "127.0.0.1:1990"
    assert device_rapi_address(entries, DeviceInfo(name="Pocket_PC", partner_ids=(795055499, 0))) == "127.0.0.1:1991"
    assert device_rapi_address(entries, DeviceInfo(name="HPC")) is None
    assert device_rapi_address(parse_device_rapi("127.0.0.1:1990"), DeviceInfo(name="HPC")) == "127.0.0.1:1990"
    assert device_rapi_address(parse_device_rapi("Pocket_PC=:1991 :1990"), None) == ":1990"
