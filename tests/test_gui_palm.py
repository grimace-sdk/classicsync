import asyncio
import struct

from test_palm_sync import FakePalm, handheld_databases

from classicsync.formats.pdb import PalmDatabase, PdbResource, write_pdb
from classicsync.gui.palm.hotsync_log import KEPT_SESSIONS, append_session, read_log
from classicsync.gui.palm.service import EVENT_FINISHED, EVENT_STATUS, EVENT_USER, PalmService
from classicsync.gui.settings import Settings
from classicsync.palm.dlp import END_OF_SYNC_NORMAL, END_OF_SYNC_OTHER
from classicsync.palm.sync import create_palm_partnership, palm_partnerships


def service_for(palm, events):
    service = PalmService(Settings(), lambda kind, payload: events.append((kind, payload)))
    service.transport_for = lambda device: palm
    return service


def test_hotsync_session_reports_progress_and_writes_the_log(run, tmp_path, monkeypatch):
    monkeypatch.setenv("CLASSICSYNC_HOME", str(tmp_path))
    events = []
    service = service_for(FakePalm(handheld_databases()), events)
    run(lambda: service._hotsync(None))
    statuses = [payload for kind, payload in events if kind == EVENT_STATUS]
    assert statuses[:2] == ["Connecting with handheld", "Identifying user"]
    assert "Synchronizing Address Book" in statuses and "Backing up handheld databases" in statuses
    assert statuses[-1] == "HotSync operation complete"
    assert (EVENT_USER, "Phil Howard") in events
    succeeded, _summary, problems = events[-1][1]
    assert events[-1][0] == EVENT_FINISHED and succeeded and not problems
    log = read_log(palm_partnerships()[0])
    assert log.startswith("HotSync operation started") and "OK Address Book" in log and "OK Memo Pad" in log
    lines = log.splitlines()
    assert lines[1:6] == ["OK Address Book", "OK Date Book", "OK To Do List", "OK Memo Pad", "OK Backup"]


def test_first_hotsync_asks_for_a_user(run, tmp_path, monkeypatch):
    monkeypatch.setenv("CLASSICSYNC_HOME", str(tmp_path))
    events = []
    palm = FakePalm(handheld_databases(), user_name="", user_id=0)
    service = service_for(palm, events)
    service.ask_user_name = lambda reply: reply(("Phil", None))
    run(lambda: service._hotsync(None))
    assert palm.user["name"] == "Phil" and palm.user["id"] >= 0x100
    assert [partnership.name for partnership in palm_partnerships()] == ["Phil"]


def test_declining_the_user_prompt_cancels(run, tmp_path, monkeypatch):
    monkeypatch.setenv("CLASSICSYNC_HOME", str(tmp_path))
    events = []
    service = service_for(FakePalm(handheld_databases(), user_name="", user_id=0), events)
    service.ask_user_name = lambda reply: reply(None)
    run(lambda: service._hotsync(None))
    succeeded, message, problems = events[-1][1]
    assert not succeeded and not problems and palm_partnerships() == []


def test_log_keeps_the_last_sessions(tmp_path):
    from classicsync.palm.sync import create_palm_partnership
    partnership = create_palm_partnership("Phil", 0x1234, base=tmp_path)
    for index in range(KEPT_SESSIONS + 3):
        append_session(partnership, [f"OK session {index}"])
    log = read_log(partnership)
    assert log.count("HotSync operation started") == KEPT_SESSIONS and "OK session 0\n" not in log


def test_a_failure_before_the_user_is_known_is_reported(run, tmp_path, monkeypatch):
    monkeypatch.setenv("CLASSICSYNC_HOME", str(tmp_path))
    events = []

    class BrokenPalm(FakePalm):
        async def read(self):
            return b""

    service = service_for(BrokenPalm(handheld_databases()), events)
    run(lambda: service._hotsync(None))
    succeeded, message, logged = events[-1][1]
    assert not succeeded and message and not logged


class RecordingPalm(FakePalm):
    def __init__(self, databases, failing_command=None):
        super().__init__(databases)
        self.failing_command = failing_command
        self.ended = []
        self.created = {}

    def answer(self, payload):
        command = payload[0]
        if command == 0x2F:
            self.ended.append(struct.unpack_from(">H", self.arguments(payload)[0])[0])
        if command == 0x1A:
            return self.reply(command, status=0x0F)
        if command == 0x18:
            name = self.arguments(payload)[0][14:-1].decode()
            self.created[name] = []
            self.handles[len(self.handles) + 1] = name
            return self.reply(command, bytes([len(self.handles)]))
        if command == 0x24:
            arguments = self.arguments(payload)
            self.created[self.handles[arguments[0][0]]].append(arguments[0][10:])
            return self.reply(command)
        if command == self.failing_command:
            return self.reply(command, status=0x01)
        return super().answer(payload)


def test_files_built_into_the_handheld_install_alongside_the_rom_copy(run, tmp_path, monkeypatch):
    monkeypatch.setenv("CLASSICSYNC_HOME", str(tmp_path))
    partnership = create_palm_partnership("Phil Howard", 0x1234)
    install = partnership.directory / "Install"
    install.mkdir()
    rom_library = PalmDatabase("StatusBarLib", "libr", "SBar", 0x0001, 1, resources=[PdbResource("code", 0, b"\0")])
    (install / "StatusBarLib.prc").write_bytes(write_pdb(rom_library))
    (install / ".DS_Store").write_bytes(b"\0")
    events = []
    palm = RecordingPalm(handheld_databases())
    run(lambda: service_for(palm, events)._hotsync(None))
    succeeded, _summary, _problems = events[-1][1]
    log = read_log(partnership)
    assert succeeded and palm.ended == [END_OF_SYNC_NORMAL]
    assert palm.created == {"StatusBarLib": [b"\0"]}
    assert "Installed file: StatusBarLib.prc" in log and ".DS_Store" not in log and "OK Backup" in log
    assert not (install / "StatusBarLib.prc").exists()


def test_an_error_mid_hotsync_still_ends_the_sync_on_the_handheld(run, tmp_path, monkeypatch):
    monkeypatch.setenv("CLASSICSYNC_HOME", str(tmp_path))
    events = []
    palm = RecordingPalm(handheld_databases(), failing_command=0x11)
    run(lambda: service_for(palm, events)._hotsync(None))
    succeeded, message, _logged = events[-1][1]
    assert not succeeded and "write_user_info" in message and palm.ended == [END_OF_SYNC_OTHER]


def test_serial_port_hands_a_connected_handheld_to_a_session(run, monkeypatch):
    from test_palm_serial import FakeSerialHandheld, serial_replies

    from classicsync.gui.palm import service as service_module
    from classicsync.palm import PadpLink

    handheld = FakeSerialHandheld(serial_replies())
    monkeypatch.setattr(service_module, "open_transport", lambda port, baud: handheld)
    service = PalmService(Settings(), lambda kind, payload: None)
    handed = []

    async def scenario():
        service.session_lock = asyncio.Lock()

        async def session(link):
            handed.append(link)
            raise asyncio.CancelledError
        service._run = session
        try:
            await service._watch_serial("/dev/ttyS0", 57600)
        except asyncio.CancelledError:
            pass

    run(scenario)
    assert isinstance(handed[0], PadpLink)
    assert handheld.bauds == [57600]
    assert service.transport_for(handed[0]) is handheld
