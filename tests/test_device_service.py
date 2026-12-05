import asyncio

import pytest
from types import SimpleNamespace

from classicsync.gui import service as service_module
from classicsync.gui.service import STATE_WAITING, DeviceService
from classicsync.gui.settings import USE_PALM, Settings, port_entry

USB_SPEC = "usb:03f0:2016"


class FakeUsb:
    def __init__(self, available=True):
        self.available = available
        self.attached = []
        self.scans = 0

    def usb_available(self):
        return self.available

    def attached_devices(self):
        self.scans += 1
        return [(spec, None) for spec in self.attached]


@pytest.fixture
def fake_usb(monkeypatch):
    fake = FakeUsb()
    monkeypatch.setattr(service_module, "usb_available", fake.usb_available)
    monkeypatch.setattr(service_module, "attached_devices", fake.attached_devices)
    monkeypatch.setattr(service_module, "USB_POLL_SECONDS", 0.01)
    monkeypatch.setattr(service_module, "RESTART_SECONDS", 0.05)
    return fake


def make_service(serial_port=None, ports=(), **settings):
    entries = [port_entry(serial_port)] if serial_port else []
    entries += [port_entry(port) for port in ports]
    device_service = DeviceService(Settings(serial_ports=entries, **settings), lambda state, announcement, error: None)
    device_service.sessions = []

    async def fake_session(port):
        device_service.sessions.append(port)
        device_service._set_state(STATE_WAITING)
        try:
            await asyncio.Event().wait()
        finally:
            device_service.sessions.append(f"closed {port}")
    device_service._run_session = fake_session
    device_service._listen = fake_session
    return device_service


class FakeDesktop:
    callers = {}
    opened = []
    failures = {}

    def __init__(self, transport, **_options):
        self.port = transport.device
        self.transport = transport
        self.closed = False

    async def start(self):
        if self.port in self.failures:
            raise self.failures[self.port]
        self.opened.append(self.port)

    async def close(self):
        self.closed = True


@pytest.fixture
def fake_desktops(monkeypatch):
    FakeDesktop.callers, FakeDesktop.opened, FakeDesktop.failures = {}, [], {}
    monkeypatch.setattr(service_module, "Desktop", FakeDesktop)
    monkeypatch.setattr(service_module, "open_transport", lambda port, baud: SimpleNamespace(device=port, name=port, baud=baud))

    async def wait_for_caller(service, desktop, port):
        caller = FakeDesktop.callers.setdefault(port, asyncio.Event())
        await caller.wait()
        return True
    monkeypatch.setattr(DeviceService, "_wait_for_caller", wait_for_caller)
    return FakeDesktop


async def wait_until(condition):
    while not condition():
        await asyncio.sleep(0.01)


def test_usb_device_replaces_a_waiting_serial_session(run, fake_usb):
    async def scenario():
        device_service = make_service(serial_port="/dev/cu.usbserial-10")
        supervisor = asyncio.create_task(device_service._supervise())
        await wait_until(lambda: device_service.sessions == ["/dev/cu.usbserial-10"])
        fake_usb.attached = [USB_SPEC]
        await wait_until(lambda: USB_SPEC in device_service.sessions)
        supervisor.cancel()
        assert device_service.sessions[:3] == ["/dev/cu.usbserial-10", "closed /dev/cu.usbserial-10", USB_SPEC]
    run(scenario)


def test_usb_only_waits_for_a_device(run, fake_usb):
    async def scenario():
        device_service = make_service()
        supervisor = asyncio.create_task(device_service._supervise())
        await wait_until(lambda: fake_usb.scans > 3)
        assert device_service.sessions == []
        assert device_service.state == STATE_WAITING
        fake_usb.attached = [USB_SPEC]
        await wait_until(lambda: device_service.sessions == [USB_SPEC])
        supervisor.cancel()
    run(scenario)


def test_usb_disabled_never_scans(run, fake_usb):
    async def scenario():
        device_service = make_service(serial_port="/dev/cu.usbserial-10", usb_enabled=False)
        fake_usb.attached = [USB_SPEC]
        supervisor = asyncio.create_task(device_service._supervise())
        await wait_until(lambda: device_service.sessions == ["/dev/cu.usbserial-10"])
        await asyncio.sleep(0.05)
        supervisor.cancel()
        assert fake_usb.scans == 0
    run(scenario)


def test_missing_libusb_falls_back_to_serial(run, fake_usb):
    fake_usb.available = False

    async def scenario():
        device_service = make_service(serial_port="/dev/cu.usbserial-10")
        fake_usb.attached = [USB_SPEC]
        supervisor = asyncio.create_task(device_service._supervise())
        await wait_until(lambda: device_service.sessions == ["/dev/cu.usbserial-10"])
        supervisor.cancel()
        assert fake_usb.scans == 0
    run(scenario)


def test_missing_serial_adapter_is_not_an_error_while_usb_is_enabled(run, fake_usb, fake_desktops):
    async def scenario():
        fake_desktops.failures["/dev/cu.usbserial-110"] = OSError(2, "could not open port /dev/cu.usbserial-110: [Errno 2]")
        device_service = make_service(serial_port="/dev/cu.usbserial-110")
        del device_service._listen
        states = []
        device_service.notify = lambda state, announcement, error: states.append((state, error))
        supervisor = asyncio.create_task(device_service._supervise())
        await wait_until(lambda: states)
        await asyncio.sleep(0.2)
        supervisor.cancel()
        assert all(error is None for state, error in states)
    run(scenario)


def test_first_port_to_be_called_wins_and_the_others_close(run, fake_usb, fake_desktops):
    async def scenario():
        device_service = make_service(ports=["/dev/ttyS0", "/dev/ttyS1"], usb_enabled=False)
        del device_service._listen
        served = []

        async def serve():
            served.append(device_service.desktop.port)
            await asyncio.Event().wait()
        device_service._serve_session = serve
        supervisor = asyncio.create_task(device_service._supervise())
        await wait_until(lambda: sorted(fake_desktops.opened) == ["/dev/ttyS0", "/dev/ttyS1"])
        fake_desktops.callers["/dev/ttyS1"].set()
        await wait_until(lambda: served)
        supervisor.cancel()
        assert served == ["/dev/ttyS1"]
    run(scenario)


def test_a_missing_port_waits_quietly_beside_the_others(run, fake_usb, fake_desktops):
    monkeypatch_errors = {"usb:07cf:2002": OSError(2, "USB device 07cf:2002 is not attached"),
                          "/dev/ttyS9": OSError(13, "could not open port /dev/ttyS9: permission denied")}

    async def scenario():
        fake_desktops.failures.update(monkeypatch_errors)
        device_service = make_service(ports=["usb:07cf:2002", "/dev/ttyS9", "/dev/ttyS0"], usb_enabled=False)
        del device_service._listen
        errors = []
        device_service.notify = lambda state, announcement, error: errors.append(error)
        supervisor = asyncio.create_task(device_service._supervise())
        await wait_until(lambda: fake_desktops.opened == ["/dev/ttyS0"])
        await asyncio.sleep(0.2)
        supervisor.cancel()
        assert [error for error in errors if error] == ["[Errno 13] could not open port /dev/ttyS9: permission denied"]
    run(scenario)


def test_palm_ports_are_left_alone(run, fake_usb):
    async def scenario():
        device_service = make_service(serial_port="/dev/ttyS0", usb_enabled=False)
        device_service.settings.serial_ports.append(port_entry("/dev/ttyS1", use=USE_PALM))
        supervisor = asyncio.create_task(device_service._supervise())
        await wait_until(lambda: device_service.sessions)
        await asyncio.sleep(0.05)
        supervisor.cancel()
        assert device_service.sessions == ["/dev/ttyS0"]
    run(scenario)


class FakeNetwork:
    def __init__(self):
        self.arrived = asyncio.Event()
        self.closed = False

    async def wait_for_device(self):
        await self.arrived.wait()
        return "network device"

    async def close(self):
        self.closed = True


def with_fake_network(device_service, network):
    async def open_network():
        return network if device_service.settings.network_enabled else None

    async def network_session(opened):
        device_service.sessions.append("network")
        await asyncio.Event().wait()
    device_service._open_network = open_network
    device_service._run_network_session = network_session


def test_network_device_replaces_a_waiting_serial_session(run, fake_usb):
    async def scenario():
        device_service = make_service(serial_port="/dev/cu.usbserial-10", usb_enabled=False, network_enabled=True)
        network = FakeNetwork()
        with_fake_network(device_service, network)
        supervisor = asyncio.create_task(device_service._supervise())
        await wait_until(lambda: device_service.sessions == ["/dev/cu.usbserial-10"])
        network.arrived.set()
        await wait_until(lambda: "network" in device_service.sessions)
        supervisor.cancel()
        assert device_service.sessions == ["/dev/cu.usbserial-10", "closed /dev/cu.usbserial-10", "network"]
    run(scenario)


def test_network_only_waits_for_a_device(run, fake_usb):
    async def scenario():
        device_service = make_service(usb_enabled=False, network_enabled=True)
        network = FakeNetwork()
        with_fake_network(device_service, network)
        supervisor = asyncio.create_task(device_service._supervise())
        await wait_until(lambda: device_service.state == STATE_WAITING)
        assert device_service.sessions == []
        network.arrived.set()
        await wait_until(lambda: device_service.sessions == ["network"])
        supervisor.cancel()
    run(scenario)


def test_unavailable_network_alone_is_reported(run, fake_usb):
    async def scenario():
        device_service = make_service(usb_enabled=False, network_enabled=True)
        errors = []
        device_service.notify = lambda state, announcement, error: errors.append(error)

        async def no_network():
            return None
        device_service._open_network = no_network
        supervisor = asyncio.create_task(device_service._supervise())
        await wait_until(lambda: any(errors))
        supervisor.cancel()
    run(scenario)


def test_gui_sync_reports_to_a_remote_device(run):
    import struct
    from types import SimpleNamespace

    from classicsync.connection.status_channel import StatusChannel

    async def scenario():
        device_service = make_service()
        status = StatusChannel("127.0.0.1", 0)
        await status.start()
        device_service.network = device_service.desktop = SimpleNamespace(status=status)
        device_service.announcement = SimpleNamespace(info=SimpleNamespace(remote_sync=True, os_major=3))
        reader, writer = await asyncio.open_connection("127.0.0.1", status.listening_port())
        assert await status.wait_for_device(5)

        async def operation():
            return SimpleNamespace(errors=[], actions=[], unresolved=[], summary=lambda: "nothing to do")
        await device_service.with_sync_status(operation)
        final = "$UPTODATE$\0".encode("utf-16-le")
        expected = struct.pack("<II", 0x005A0000, 0x005B0000) + struct.pack("<I", 0x00010000 | len(final)) + final
        assert await asyncio.wait_for(reader.readexactly(len(expected)), 5) == expected
        writer.close()
        status.close()
    run(scenario)


def test_known_usb_cradles_in_the_port_list_are_left_to_the_usb_watch(run, fake_usb):
    async def scenario():
        device_service = make_service(ports=["usb:07cf:2002", "usb:1234:5678", "/dev/ttyS0"])
        supervisor = asyncio.create_task(device_service._supervise())
        await wait_until(lambda: len(device_service.sessions) == 2)
        await asyncio.sleep(0.05)
        supervisor.cancel()
        assert sorted(device_service.sessions) == ["/dev/ttyS0", "usb:1234:5678"]
    run(scenario)
