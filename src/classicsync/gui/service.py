import asyncio
import errno
import logging
import threading
from datetime import datetime, timezone

from ..connection.dccm import STATUS_NETWORK_DISABLED, STATUS_NO_PARTNERSHIP
from ..connection.desktop import Desktop
from ..connection.network import NetworkDesktop
from ..connection.status_channel import (
    REQUEST_CLOSED, REQUEST_STATUS, REQUEST_SYNC, REQUEST_SYNC_CANCEL, ProgressRelay, sync_result,
)
from ..connection.scanner import AUTOBAUD_SPEEDS, DTR_DROP_SECONDS
from ..i18n import _
from ..link.ppp import HANDSHAKE_REQUEST
from ..link.transport import OpenedTransport, open_transport, port_has_baud
from ..link.pcconnect import DEFAULT_USB_SPEC as PC_CONNECT_USB_SPEC
from ..link.usb import KNOWN_DEVICES, attached_devices, parse_spec, require_pyusb, usb_available, usb_backend
from ..pcconnect import PcConnectSession, open_pc_connect_transport
from ..rapi.structures import datetime_to_filetime
from ..sync import Partnership
from ..sync.partners import match_partnership
from .settings import USE_WINDOWS_CE

log = logging.getLogger("classicsync.gui")

STATE_DISABLED = "disabled"
STATE_WAITING = "waiting"
STATE_CONNECTING = "connecting"
STATE_CONNECTED = "connected"

RESTART_SECONDS = 3.0
USB_POLL_SECONDS = 0.5
AUTOBAUD_ATTEMPT_SECONDS = 30.0
PC_CONNECT_POLL_SECONDS = 1.0
SHARED_USB_LISTEN_SECONDS = 2.0
PC_CONNECT_USB_SETTING = "usb"
CALLER_POLL_SECONDS = 0.25
REMOTE_STATUS_WAIT = 30.0


def pc_connect_attached():
    try:
        core, _util = require_pyusb()
        vendor_id, product_id = parse_spec(PC_CONNECT_USB_SPEC)
        return core.find(backend=usb_backend(), idVendor=vendor_id, idProduct=product_id) is not None
    except Exception as error:
        log.info("USB enumeration unavailable: %s", error)
        return False


def found_by_usb_watch(port):
    vendor_product = port.split(":")[1:]
    if not port.startswith("usb:") or len(vendor_product) != 2:
        return False
    try:
        return (int(vendor_product[0], 16), int(vendor_product[1], 16)) in KNOWN_DEVICES
    except ValueError:
        return False


class DeviceService:
    def __init__(self, settings, notify):
        self.settings = settings
        self.notify = notify
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run_loop, name="classicsync-service", daemon=True)
        self.state = STATE_DISABLED
        self.announcement = None
        self.desktop = None
        self.client = None
        self.client_lock = None
        self.supervisor = None
        self.proxy_server = None
        self.error = None
        self.request_password = None
        self.usb_ready = None
        self.network = None
        self.network_available = None
        self.status_relay = None
        self.status_task = None
        self.on_sync_request = None
        self.on_sync_cancel = None

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def start(self):
        self.thread.start()
        self.submit(self._start())

    def stop(self):
        future = self.submit(self._shutdown())
        try:
            future.result(5)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)

    def submit(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    def restart(self):
        self.submit(self._restart())

    def suspend(self, reason=None):
        return self.submit(self._suspend(reason))

    async def _start(self):
        self.client_lock = asyncio.Lock()
        self.supervisor = asyncio.create_task(self._supervise())

    async def _restart(self):
        if self.supervisor:
            self.supervisor.cancel()
            try:
                await self.supervisor
            except (asyncio.CancelledError, Exception):
                pass
        await self._close_desktop()
        await self._close_network()
        self.supervisor = asyncio.create_task(self._supervise())

    async def _suspend(self, reason):
        if self.supervisor:
            self.supervisor.cancel()
            try:
                await self.supervisor
            except (asyncio.CancelledError, Exception):
                pass
            self.supervisor = None
        await self._close_desktop()
        await self._close_network()
        self._set_state(STATE_DISABLED, error=reason)

    async def _shutdown(self):
        if self.supervisor:
            self.supervisor.cancel()
        await self._close_desktop()
        await self._close_network()

    def _set_state(self, state, announcement=None, error=None):
        self.state = state
        self.announcement = announcement
        self.error = error
        self.notify(state, announcement, error)

    async def _close_desktop(self):
        if self.status_task:
            self.status_task.cancel()
            self.status_task = None
        if self.proxy_server:
            self.proxy_server.close()
            self.proxy_server = None
        if self.client:
            self.client.close()
            self.client = None
        if self.desktop:
            try:
                await self.desktop.close()
            except Exception:
                pass
            if self.desktop is self.network:
                self.network = None
            self.desktop = None

    async def _close_network(self):
        network, self.network = self.network, None
        if network is not None:
            await network.close()

    async def _open_network(self):
        if not self.settings.network_enabled:
            await self._close_network()
            self.network_available = None
            return None
        if self.network is not None:
            return self.network
        network = NetworkDesktop(rapi_address=self.settings.network_device_rapi or None, password_provider=self._password_provider,
                                 partnership_policy=self._network_policy)
        try:
            await network.start()
        except OSError as error:
            log.warning("network connections unavailable: %s", error)
            await network.close()
            self.network_available = False
            return None
        self.network_available = True
        self.network = network
        return network

    def is_network(self):
        return self.desktop is not None and self.desktop is self.network

    def _pc_connect_port(self):
        if self.settings.pcconnect_enabled and self.settings.pcconnect_port not in ("", PC_CONNECT_USB_SETTING):
            return self.settings.pcconnect_port
        return ""

    def _serial_ports(self, usb=False):
        ports = [entry["port"] for entry in self.settings.listening_ports(USE_WINDOWS_CE)]
        return [port for port in ports if not (usb and found_by_usb_watch(port))]

    def is_pc_connect(self, port):
        return bool(self.settings.pcconnect_port) and port == self.settings.pcconnect_port

    async def _usb_enabled(self):
        if not self.settings.usb_enabled:
            return False
        if self.usb_ready is None:
            self.usb_ready = await asyncio.to_thread(usb_available)
        return self.usb_ready

    async def _attached_usb(self):
        devices = await asyncio.to_thread(attached_devices)
        if devices:
            return devices[0][0]
        if self.settings.pcconnect_enabled and await asyncio.to_thread(pc_connect_attached):
            return PC_CONNECT_USB_SPEC
        return None

    async def _usb_while_waiting(self):
        while True:
            if self.state == STATE_WAITING:
                spec = await self._attached_usb()
                if spec:
                    return spec
            await asyncio.sleep(USB_POLL_SECONDS)

    async def _supervise(self):
        while True:
            usb = await self._usb_enabled()
            if not (self._pc_connect_port() or self._serial_ports(usb) or usb or self.settings.network_enabled):
                await self._close_network()
                self._set_state(STATE_DISABLED)
                return
            try:
                await self._run_next_session(usb)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log.info("connection ended: %s", error)
                missing_port = usb and getattr(error, "errno", None) == errno.ENOENT
                self._set_state(STATE_WAITING, error=None if missing_port else str(error))
            await self._close_desktop()
            await self._pause(usb)

    async def _pause(self, usb):
        if not usb:
            await asyncio.sleep(RESTART_SECONDS)
            return
        try:
            await asyncio.wait_for(self._usb_while_waiting(), RESTART_SECONDS)
        except asyncio.TimeoutError:
            pass

    async def _run_next_session(self, usb):
        spec = await self._attached_usb() if usb else None
        if spec:
            await self._run_session(spec)
            return
        network = await self._open_network()
        watches = {}
        if usb:
            watches[asyncio.create_task(self._usb_while_waiting())] = "usb"
        if network:
            watches[asyncio.create_task(network.wait_for_device())] = "network"
        pc_connect_port = self._pc_connect_port()
        if pc_connect_port:
            watches[asyncio.create_task(self._run_session(pc_connect_port))] = "session"
        else:
            for port in self._serial_ports(usb):
                watches[asyncio.create_task(self._listen(port))] = "serial"
        if not watches:
            raise ConnectionError(_("network connections are not available"))
        if not pc_connect_port:
            self._set_state(STATE_WAITING)
        try:
            done, pending = await asyncio.wait(watches, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in watches:
                if not task.done():
                    task.cancel()
        winner = next(task for task in watches if task in done)
        for task in watches:
            if task is winner:
                continue
            try:
                result = await task
            except (asyncio.CancelledError, Exception):
                continue
            if watches[task] == "serial":
                await result.close()
        kind = watches[winner]
        if kind == "session":
            winner.result()
            return
        if kind == "network":
            winner.result()
            log.info("network device connected")
            await self._run_network_session(network)
            return
        await self._close_network()
        if kind == "usb":
            log.info("USB device %s attached", winner.result())
            await self._run_session(winner.result())
            return
        self.desktop = winner.result()
        log.info("device calling on %s", self.desktop.transport.name)
        self._set_state(STATE_CONNECTING)
        await self._serve_session()

    async def _listen(self, port):
        reported = None
        while True:
            desktop = Desktop(open_transport(port, self._starting_baud(port)), password_provider=self._password_provider,
                              partnership_policy=self._partnership_policy)
            try:
                await desktop.start()
            except BaseException as error:
                await self._close_quietly(desktop)
                if not isinstance(error, OSError):
                    raise
                if str(error) != reported:
                    reported = str(error)
                    log.info("%s unavailable: %s", port, error)
                    if error.errno != errno.ENOENT:
                        self._set_state(STATE_WAITING, error=str(error))
                await asyncio.sleep(RESTART_SECONDS)
                continue
            try:
                if await self._wait_for_caller(desktop, port):
                    return desktop
            except BaseException:
                await self._close_quietly(desktop)
                raise
            await self._close_quietly(desktop)

    async def _close_quietly(self, desktop):
        try:
            await desktop.close()
        except Exception:
            pass

    async def _wait_for_caller(self, desktop, port):
        autobaud = None
        if port_has_baud(port) and not self._fixed_baud(port):
            autobaud = asyncio.create_task(self._autobaud(desktop))
        try:
            while not (desktop.link.handshaken or desktop.device):
                if desktop.link.finished.done():
                    return False
                desktop.device_changed.clear()
                waiter = asyncio.create_task(desktop.device_changed.wait())
                await asyncio.wait({waiter, desktop.link.finished}, timeout=CALLER_POLL_SECONDS, return_when=asyncio.FIRST_COMPLETED)
                waiter.cancel()
            return True
        finally:
            if autobaud:
                autobaud.cancel()

    async def _run_network_session(self, network):
        self.desktop = network
        if network.status and network.device and network.device.info and network.device.info.remote_sync:
            self.status_task = asyncio.create_task(self._relay_status_requests(network.status))
        await self._serve_session()

    async def _relay_status_requests(self, status):
        while True:
            request = await status.next_request()
            if request == REQUEST_STATUS:
                await status.repeat()
            elif request == REQUEST_SYNC and self.on_sync_request:
                self.on_sync_request()
            elif request == REQUEST_SYNC_CANCEL and self.on_sync_cancel:
                self.on_sync_cancel()
            elif request == REQUEST_CLOSED:
                log.info("device closed its sync status window")

    def _fixed_baud(self, port):
        return next((entry["baud"] for entry in self.settings.serial_ports if entry["port"] == port), 0)

    def _starting_baud(self, port):
        return self._fixed_baud(port) or self.settings.last_baud or AUTOBAUD_SPEEDS[0]

    async def _run_session(self, port):
        if self.is_pc_connect(port):
            await self._run_pc_connect_session(port)
            return
        if port == PC_CONNECT_USB_SPEC and self.settings.pcconnect_enabled:
            transport = await self._listen_for_activesync(port)
            if transport is None:
                await self._run_pc_connect_session(port)
                return
        else:
            transport = open_transport(port, self._starting_baud(port))
        self.desktop = Desktop(transport, password_provider=self._password_provider, partnership_policy=self._partnership_policy)
        await self.desktop.start()
        self._set_state(STATE_WAITING)
        await self._serve_session()

    async def _listen_for_activesync(self, port):
        transport = open_pc_connect_transport(port)
        await transport.open()
        received = bytearray()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + SHARED_USB_LISTEN_SECONDS
        try:
            while HANDSHAKE_REQUEST not in received:
                data = await asyncio.wait_for(transport.read(), max(0.0, deadline - loop.time()))
                if not data:
                    raise OSError(errno.ENOENT, f"USB device {port} went away")
                received += data
        except asyncio.TimeoutError:
            await transport.close()
            return None
        except BaseException:
            await transport.close()
            raise
        log.info("%s called with ActiveSync", port)
        transport.coalesce_writes = True
        return OpenedTransport(transport, received)

    async def _run_pc_connect_session(self, port):
        session = PcConnectSession(open_pc_connect_transport(port))
        self.desktop = session
        await session.start()
        host, _separator, proxy_port = self.settings.rapi_proxy.rpartition(":")
        try:
            self.proxy_server = await session.serve_rapi_proxy(host or "127.0.0.1", int(proxy_port))
        except OSError as error:
            log.warning("RAPI proxy unavailable on %s: %s", self.settings.rapi_proxy, error)
        self._set_state(STATE_WAITING)
        connected = None
        while True:
            device = session.device
            if device is not connected:
                if self.client:
                    self.client.close()
                    self.client = None
                connected = device
                if device:
                    self._set_state(STATE_CONNECTED, device)
                    if self.settings.sync_clock_on_connect:
                        asyncio.create_task(self._sync_clock())
                else:
                    self._set_state(STATE_WAITING)
            if session.run_task.done():
                raise ConnectionError(_("the PC Connect session stopped"))
            if not device and port == PC_CONNECT_USB_SPEC and not await asyncio.to_thread(pc_connect_attached):
                return
            session.device_changed.clear()
            try:
                await asyncio.wait_for(session.device_changed.wait(), PC_CONNECT_POLL_SECONDS)
            except asyncio.TimeoutError:
                pass

    async def _autobaud(self, desktop):
        transport = desktop.transport
        speeds = list(AUTOBAUD_SPEEDS)
        index = speeds.index(transport.baud) if transport.baud in speeds else 0
        while True:
            await asyncio.sleep(AUTOBAUD_ATTEMPT_SECONDS)
            if desktop.link.handshaken:
                continue
            index = (index + 1) % len(speeds)
            log.info("autobaud %s: trying %d", transport.name, speeds[index])
            await transport.set_dtr(False)
            await asyncio.sleep(DTR_DROP_SECONDS)
            await transport.set_baud(speeds[index])
            desktop.link.decoder.reset()
            await transport.set_dtr(True)

    async def _serve_session(self):
        host, separator, port = self.settings.rapi_proxy.rpartition(":")
        try:
            self.proxy_server = await self.desktop.serve_rapi_proxy(host or "127.0.0.1", int(port))
        except OSError as error:
            log.warning("RAPI proxy unavailable on %s: %s", self.settings.rapi_proxy, error)
        self.desktop.link.add_listener(self._link_event)
        while True:
            self.desktop.device_changed.clear()
            if self.desktop.device:
                if self.client:
                    self.client.close()
                    self.client = None
                baud = self.desktop.transport.baud
                if baud and baud != self.settings.last_baud:
                    self.settings.last_baud = baud
                    self.settings.save()
                self._set_state(STATE_CONNECTED, self.desktop.device)
                if self.settings.sync_clock_on_connect:
                    asyncio.create_task(self._sync_clock())
            elif self.state == STATE_CONNECTED:
                if self.client:
                    self.client.close()
                    self.client = None
                self._set_state(STATE_WAITING)
            waiter = asyncio.create_task(self.desktop.device_changed.wait())
            done, pending = await asyncio.wait({waiter, self.desktop.link.finished}, return_when=asyncio.FIRST_COMPLETED)
            if waiter not in done:
                waiter.cancel()
                raise ConnectionError(self.desktop.link.close_reason or _("link closed"))

    async def _password_provider(self, announcement, attempt):
        saved_key = f"{announcement.key:08x}"
        saved = self.settings.saved_passwords.get(saved_key)
        if saved is not None and attempt == 0:
            return saved
        if saved is not None:
            self.settings.saved_passwords.pop(saved_key, None)
            self.settings.save()
            attempt = 0
        if not self.request_password:
            return None
        future = self.loop.create_future()

        def reply(result):
            self.loop.call_soon_threadsafe(lambda: future.done() or future.set_result(result))

        self.request_password(announcement, attempt, reply)
        result = await future
        if not result:
            return None
        password, save = result
        if save:
            self.settings.saved_passwords[saved_key] = password
            self.settings.save()
        return password

    async def _network_policy(self, announcement):
        if self.desktop is not None and not self.is_network() and self.state in (STATE_CONNECTING, STATE_CONNECTED):
            return STATUS_NETWORK_DISABLED
        return await self._partnership_policy(announcement)

    async def _partnership_policy(self, announcement):
        if not announcement.info.remote_sync:
            return 0
        if match_partnership(announcement.info.partner_ids, Partnership.list_all()) is None:
            return STATUS_NO_PARTNERSHIP
        return 0

    def _link_event(self, event):
        if event == "handshake" and self.state == STATE_WAITING:
            self._set_state(STATE_CONNECTING)

    async def rapi(self):
        async with self.client_lock:
            if self.state != STATE_CONNECTED or not self.desktop:
                raise ConnectionError(_("no device connected"))
            if self.client is None:
                self.client = await self.desktop.open_rapi()
            return self.client

    async def with_rapi(self, operation):
        client = await self.rapi()
        try:
            return await operation(client)
        except ConnectionError:
            async with self.client_lock:
                if self.client is client:
                    self.client.close()
                    self.client = None
            raise

    def remote_sync_requested(self):
        announcement = self.announcement
        return self.is_network() and announcement is not None and announcement.info is not None and announcement.info.remote_sync

    def status_progress(self, update):
        if self.status_relay:
            self.status_relay(update)

    async def with_sync_status(self, operation):
        status = self.desktop.status if self.is_network() and self.remote_sync_requested() else None
        if status is not None and not status.seen:
            await status.wait_for_device(REMOTE_STATUS_WAIT)
        if status is None or not status.seen:
            return await operation()
        relay = ProgressRelay(status)
        self.status_relay = relay
        await status.started()
        try:
            report = await operation()
        except asyncio.CancelledError:
            await relay.flush()
            await status.finished(status.last_text)
            raise
        except Exception as error:
            await relay.flush()
            await status.finished(str(error), error=True)
            raise
        finally:
            self.status_relay = None
        await relay.flush()
        text, failed = sync_result(report, self.announcement.info.os_major)
        await status.finished(text, error=failed)
        return report

    async def _sync_clock(self):
        async def set_clock(client):
            offset = datetime.now().astimezone().utcoffset()
            bias = -int(offset.total_seconds() // 60) if offset else 0
            await client.sync_time_to_pc(datetime_to_filetime(datetime.now(timezone.utc)), bias & 0xFFFFFFFF)
        try:
            await self.with_rapi(set_clock)
        except Exception as error:
            log.info("clock sync failed: %s", error)
