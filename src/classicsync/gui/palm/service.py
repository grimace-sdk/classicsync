import asyncio
import concurrent.futures
import logging
import threading
from pathlib import Path

from ...i18n import _
from ...link.transport import open_transport
from ...link.usb import usb_available
from ...palm import DlpClient, NetSyncLink, PadpLink, PalmUsbTransport
from ...palm.serial import LISTEN_BAUD
from ...palm.card import CardError, choose_volume, install_to_card
from ...palm.conduits import BackupConduit
from ...palm.dlp import END_OF_SYNC_CANCELLED, END_OF_SYNC_OTHER, DlpError
from ...palm.install import InstallError, install_files, load_installables
from ...palm.sync import create_palm_partnership, find_palm_partnership, synchronize_handheld
from ...palm.usb import hotsync_palm
from ...palm.users import new_identifier, set_user
from ..settings import USE_PALM
from .hotsync_log import append_session, conduit_line, stamp

log = logging.getLogger("classicsync.gui.palm")

POLL_SECONDS = 0.5
SERIAL_RETRY_SECONDS = 3
END_OF_SYNC_SECONDS = 5
INSTALL_FOLDER = "Install"
CARD_INSTALL_FOLDER = "Card"
CARD_KEEPALIVE_SECONDS = 20

EVENT_STARTED = "started"
EVENT_STATUS = "status"
EVENT_USER = "user"
EVENT_STAGE = "stage"
EVENT_FINISHED = "finished"
EVENT_CARD_CONNECTED = "card-connected"
EVENT_CARD_CLOSED = "card-closed"

STAGE_CONNECTING = 1
STAGE_IDENTIFIED = 2
STAGE_SYNCHRONIZING = 3


class HotSyncCancelled(Exception):
    pass


class PalmService:
    def __init__(self, settings, notify):
        self.settings = settings
        self.notify = notify
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run_loop, name="classicsync-palm", daemon=True)
        self.watchers = []
        self.session = None
        self.session_lock = None
        self.syncing = False
        self.ask_user_name = None
        self.card_listener = None
        self.card_operations = None

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def start(self):
        self.thread.start()
        self.restart()

    def restart(self):
        asyncio.run_coroutine_threadsafe(self._restart(), self.loop)

    def stop(self):
        future = asyncio.run_coroutine_threadsafe(self._stop_watching(), self.loop)
        try:
            future.result(5)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)

    def cancel(self):
        if self.session:
            self.loop.call_soon_threadsafe(self.session.cancel)

    async def _stop_watching(self):
        watchers, self.watchers = self.watchers, []
        for watcher in watchers:
            watcher.cancel()
        for watcher in watchers:
            try:
                await watcher
            except (asyncio.CancelledError, Exception):
                pass

    async def _restart(self):
        await self._stop_watching()
        if self.session_lock is None:
            self.session_lock = asyncio.Lock()
        if self.settings.palm_usb_enabled and await asyncio.to_thread(usb_available):
            self.watchers.append(asyncio.create_task(self._watch()))
        for entry in self.settings.listening_ports(USE_PALM):
            self.watchers.append(asyncio.create_task(self._watch_serial(entry["port"], entry["baud"] or None)))

    async def _watch(self):
        while True:
            device = await asyncio.to_thread(hotsync_palm)
            if device is None:
                await asyncio.sleep(POLL_SECONDS)
                continue
            await self._run(device)
            while await asyncio.to_thread(hotsync_palm) is not None:
                await asyncio.sleep(POLL_SECONDS)

    async def _watch_serial(self, port, baud):
        reported = None
        while True:
            transport = open_transport(port, LISTEN_BAUD)
            try:
                await transport.open()
                link = PadpLink(transport, baud)
                await link.accept()
            except asyncio.CancelledError:
                await transport.close()
                raise
            except Exception as error:
                await transport.close()
                if str(error) != reported:
                    reported = str(error)
                    log.info("serial HotSync on %s: %s", port, error)
                await asyncio.sleep(SERIAL_RETRY_SECONDS)
                continue
            reported = None
            await self._run(link)

    async def _run(self, device):
        async with self.session_lock:
            session = self._card_session(device) if self.card_listener else self._hotsync(device)
            self.session = asyncio.create_task(session)
            try:
                await self.session
            except asyncio.CancelledError:
                if not self.session.cancelled():
                    raise
            except Exception as error:
                log.info("HotSync failed: %s", error)
            self.session = None

    def transport_for(self, device):
        if isinstance(device, PadpLink):
            return device.transport
        return PalmUsbTransport(device)

    async def _connect(self, device, transport):
        if isinstance(device, PadpLink):
            return device
        await transport.open()
        link = NetSyncLink(transport)
        await link.accept()
        return link

    def emit(self, kind, payload=None):
        self.notify(kind, payload)

    def pc_identifier(self):
        if not self.settings.palm_pc_id:
            self.settings.palm_pc_id = new_identifier()
            self.settings.save()
        return self.settings.palm_pc_id

    async def request_user_name(self):
        if not self.ask_user_name:
            return None
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self.ask_user_name(lambda name: loop.call_soon_threadsafe(lambda: future.done() or future.set_result(name)))
        return await future

    async def _identify(self, client):
        user = await client.read_user_info()
        if not user.name:
            chosen = await self.request_user_name()
            if not chosen:
                raise HotSyncCancelled(_("No user name was chosen"))
            name, user_id = chosen
            await set_user(client, name, self.pc_identifier(), user_id=user_id)
            user = await client.read_user_info()
        elif not user.synced:
            await set_user(client, user.name, self.pc_identifier())
            user = await client.read_user_info()
        partnership = find_palm_partnership(user) or create_palm_partnership(user.name, user.user_id)
        return user, partnership

    async def _install_queue(self, client, partnership):
        folder = Path(partnership.directory) / INSTALL_FOLDER
        files = sorted(path for path in folder.iterdir() if path.is_file() and not path.name.startswith(".")) if folder.is_dir() else []
        lines = await self._install_card_queue(client, folder / CARD_INSTALL_FOLDER)
        if not files:
            return lines
        self.emit(EVENT_STATUS, _("Installing handheld applications"))
        for path in files:
            try:
                result = await install_files(client, load_installables([path]))
            except (InstallError, DlpError) as error:
                lines.append(_("Install failed: {name} ({error})").format(name=path.name, error=error))
                continue
            path.unlink()
            lines.append(_("Installed file: {name}").format(name=path.name))
            if result.reset_needed:
                await client.reset_system()
        return lines

    async def _install_card_queue(self, client, folder):
        files = sorted(path for path in folder.iterdir() if path.is_file()) if folder.is_dir() else []
        if not files:
            return []
        self.emit(EVENT_STATUS, _("Copying files to the expansion card"))
        try:
            volume = await choose_volume(client)
        except CardError as error:
            return [_("Install failed: {name} ({error})").format(name=path.name, error=error) for path in files]
        lines = []
        for path in files:
            try:
                installed = await install_to_card(client, volume, [path])
            except (DlpError, OSError) as error:
                lines.append(_("Install failed: {name} ({error})").format(name=path.name, error=error))
                continue
            path.unlink()
            lines.append(_("Copied to card: {path}").format(path=installed[0]))
        return lines

    def open_card_session(self, listener):
        self.card_listener = listener

    def close_card_session(self):
        self.card_listener = None
        operations = self.card_operations
        if operations is not None:
            self.loop.call_soon_threadsafe(operations.put_nowait, None)

    def submit_card(self, operation):
        future = concurrent.futures.Future()
        operations = self.card_operations
        if operations is None:
            future.set_exception(ConnectionError(_("the handheld is not connected")))
            return future
        self.loop.call_soon_threadsafe(operations.put_nowait, (operation, future))
        return future

    async def _card_session(self, device):
        transport = self.transport_for(device)
        client = None
        self.card_operations = asyncio.Queue()
        try:
            client = DlpClient(await self._connect(device, transport))
            self.emit(EVENT_CARD_CONNECTED, client)
            while self.card_listener:
                try:
                    item = await asyncio.wait_for(self.card_operations.get(), CARD_KEEPALIVE_SECONDS)
                except asyncio.TimeoutError:
                    await client.volume_refs()
                    continue
                if item is None:
                    break
                operation, future = item
                try:
                    future.set_result(await operation(client))
                except Exception as error:
                    future.set_exception(error)
                    if isinstance(error, ConnectionError):
                        raise
            await client.end_of_sync()
            self.emit(EVENT_CARD_CLOSED, None)
        except asyncio.CancelledError:
            await self._end_quietly(client, END_OF_SYNC_CANCELLED)
            self.emit(EVENT_CARD_CLOSED, None)
            raise
        except Exception as error:
            self.emit(EVENT_CARD_CLOSED, str(error))
        finally:
            operations, self.card_operations = self.card_operations, None
            while not operations.empty():
                item = operations.get_nowait()
                if item:
                    item[1].set_exception(ConnectionError(_("the handheld is not connected")))
            await transport.close()

    async def _hotsync(self, device):
        self.syncing = True
        self.emit(EVENT_STARTED)
        self.emit(EVENT_STATUS, _("Connecting with handheld"))
        self.emit(EVENT_STAGE, STAGE_CONNECTING)
        transport = self.transport_for(device)
        client = None
        partnership = None
        lines = []
        messages = []
        completed = False
        started = stamp()
        try:
            client = DlpClient(await self._connect(device, transport))
            self.emit(EVENT_STATUS, _("Identifying user"))
            user, partnership = await self._identify(client)
            self.emit(EVENT_USER, user.name)
            self.emit(EVENT_STAGE, STAGE_IDENTIFIED)
            lines += await self._install_queue(client, partnership)
            self.emit(EVENT_STAGE, STAGE_SYNCHRONIZING)

            def conduit_started(conduit):
                if isinstance(conduit, BackupConduit):
                    self.emit(EVENT_STATUS, _("Backing up handheld databases"))
                else:
                    self.emit(EVENT_STATUS, _("Synchronizing {conduit}").format(conduit=_(conduit.display_name)))

            report = await synchronize_handheld(client, partnership, self.pc_identifier(), on_conduit=conduit_started,
                                                log=messages.append)
            lines += self.conduit_lines(report) + messages
            await client.end_of_sync()
            completed = True
            self.emit(EVENT_STATUS, _("HotSync operation complete"))
            self.emit(EVENT_FINISHED, (True, report.summary(), bool(report.errors)))
        except asyncio.CancelledError:
            await self._end_quietly(client, END_OF_SYNC_CANCELLED)
            self.emit(EVENT_FINISHED, (False, "", False))
            raise
        except HotSyncCancelled:
            await self._end_quietly(client, END_OF_SYNC_CANCELLED)
            self.emit(EVENT_FINISHED, (False, "", False))
        except Exception as error:
            await self._end_quietly(client, END_OF_SYNC_OTHER)
            lines.append(_("HotSync Error: {error}").format(error=error))
            self.emit(EVENT_FINISHED, (False, str(error), partnership is not None))
        finally:
            self.syncing = False
            if partnership is not None:
                append_session(partnership, lines, completed, started)
            await transport.close()

    @staticmethod
    def conduit_lines(report):
        from ...palm.conduits import CONDUITS
        lines = []
        names = {conduit.object_type.key: conduit.display_name for conduit in CONDUITS if getattr(conduit, "object_type", None)}
        for key, name in names.items():
            messages = sum(1 for action in report.actions if action.object_type == key and action.error)
            lines.append(conduit_line(_(name), key in report.skipped_types, messages))
        backup_failed = any(error.startswith(BackupConduit.display_name + ":") for error in report.errors)
        lines.append(conduit_line(_(BackupConduit.display_name), backup_failed, 0))
        return lines

    async def _end_quietly(self, client, status):
        if client is None:
            return
        try:
            await asyncio.wait_for(client.end_of_sync(status), END_OF_SYNC_SECONDS)
        except Exception:
            pass
