import asyncio
import posixpath
import struct
from datetime import datetime

import pytest

from classicsync.link.transport import Transport
from classicsync.palm import DlpClient, NetSyncLink
from classicsync.palm.card import CHUNK_SIZE, CardError, choose_volume, find_files, install_to_card, list_directory, read_file, write_file
from classicsync.palm.dlp import parse_directory_entries
from classicsync.palm.netsync import HEADER

HELLO = bytes.fromhex("90010000000000000020000000080000010000000000")
OPTIONS = bytes.fromhex("9201000000000000002000000024ffffffff003c003c40000000010000000000040000000400003c003c0000000000000000")
VOLUME = 1
NOT_FOUND = 5
DIRECTORY = 0x10
PALM_NOON_2026_11_30 = 3878884800


class FakeCardHandheld(Transport):
    def __init__(self, files=None, card=True):
        self.files = dict(files or {})
        self.directories = {"/"}
        for path in self.files:
            self.add_parents(path)
        self.card = card
        self.handles = {}
        self.incoming = asyncio.Queue()
        self.pending = b""
        self.receiving = None
        self.write_sizes = []
        self.requests = []
        self.incoming.put_nowait(HEADER.pack(1, 0xFF, len(HELLO)) + HELLO)

    def add_parents(self, path):
        parent = posixpath.dirname(path)
        while parent not in self.directories:
            self.directories.add(parent)
            parent = posixpath.dirname(parent)

    async def read(self):
        return await self.incoming.get()

    def write(self, data):
        self.pending += data

    def send(self, xid, payload):
        self.incoming.put_nowait(HEADER.pack(1, xid, len(payload)) + payload)

    async def drain(self):
        while len(self.pending) >= HEADER.size:
            _kind, xid, length = HEADER.unpack(self.pending[:HEADER.size])
            if len(self.pending) < HEADER.size + length:
                return
            payload = self.pending[HEADER.size:HEADER.size + length]
            self.pending = self.pending[HEADER.size + length:]
            if self.receiving is not None:
                path, request_xid = self.receiving
                self.receiving = None
                assert xid == request_xid % 0xFE + 1
                self.files[path] += payload
                self.write_sizes.append(len(payload))
                self.send(xid, self.reply(0x46, struct.pack(">I", len(payload))))
                continue
            self.last_xid = xid
            self.requests.append(payload)
            for message in self.answer(payload):
                self.send(xid, message)

    def arguments(self, payload):
        offset = 2
        found = []
        for _ in range(payload[1]):
            identifier = payload[offset]
            if identifier & 0x80:
                length = struct.unpack_from(">H", payload, offset + 2)[0]
                offset += 4
            elif identifier & 0x40:
                length = struct.unpack_from(">I", payload, offset + 2)[0]
                offset += 6
            else:
                length = payload[offset + 1]
                offset += 2
            found.append(payload[offset:offset + length])
            offset += length
        return found

    def reply(self, command, *arguments, status=0):
        body = b"".join(bytes([0x20 + index | 0x80, 0]) + struct.pack(">H", len(data)) + data for index, data in enumerate(arguments))
        return struct.pack(">BBH", command | 0x80, len(arguments), status) + body

    def open_handle(self, path):
        handle = 0x1000 + len(self.handles)
        self.handles[handle] = path
        return handle

    def directory_listing(self, path):
        names = []
        for child in sorted(self.directories | set(self.files)):
            if child != "/" and posixpath.dirname(child) == path:
                names.append((posixpath.basename(child), DIRECTORY if child in self.directories else 0x20))
        return names

    def answer(self, payload):
        command = payload[0]
        if command == 0x12:
            return [OPTIONS]
        if command == 0x13:
            return [bytes.fromhex("9300000000000000")]
        arguments = self.arguments(payload)
        data = arguments[0] if arguments else b""
        if command == 0x2F:
            return [self.reply(command)]
        if command == 0x55:
            if not self.card:
                return [self.reply(command, status=0x290D)]
            return [self.reply(command, struct.pack(">HH", 1, VOLUME))]
        if command == 0x56:
            return [self.reply(command, struct.pack(">IIIIHHII", 1, 0x76666174, 0, 0x6C696273, 0, 1, 0x73646967, 0))]
        if command == 0x57:
            return [self.reply(command, b"T3 CARD\0")]
        if command == 0x59:
            return [self.reply(command, struct.pack(">II", 1024 * 1024, 64 * 1024 * 1024))]
        if command == 0x40:
            directory = b"/PALM/Launcher/" if data[2:-1] in (b".prc", b".pdb") else b""
            return [self.reply(command, struct.pack(">H", len(directory)) + directory)]
        if command == 0x44:
            path = data[4:-1].decode()
            if struct.unpack_from(">H", data, 2)[0] == 0x1F:
                self.files[path] = b""
                self.add_parents(path)
            if path not in self.files and path not in self.directories:
                return [self.reply(command, status=NOT_FOUND)]
            return [self.reply(command, struct.pack(">I", self.open_handle(path)))]
        if command == 0x50:
            path = data[2:-1].decode()
            if path in self.directories:
                return [self.reply(command, status=9)]
            self.directories.add(path)
            return [self.reply(command)]
        handle, = struct.unpack_from(">I", data)
        path = self.handles.get(handle)
        if command == 0x45:
            del self.handles[handle]
            return [self.reply(command)]
        if command == 0x5C:
            return [self.reply(command, struct.pack(">I", len(self.files[path])))]
        if command == 0x4E:
            return [self.reply(command, struct.pack(">I", PALM_NOON_2026_11_30))]
        if command == 0x47:
            length = struct.unpack_from(">I", data, 4)[0]
            content = self.files[path][:length]
            self.files[path] = self.files[path][length:] + content
            half = len(content) // 2
            return [self.reply(command, struct.pack(">I", len(content))), content[:half], content[half:]]
        if command == 0x46:
            assert payload[2] == 0x60
            self.receiving = path, self.last_xid
            return [self.reply(command)]
        if command == 0x51:
            iterator = struct.unpack_from(">I", data, 4)[0]
            listing = self.directory_listing(path)
            if not listing:
                return [self.reply(command, status=0x290D)]
            batch = listing[iterator:iterator + 2]
            following = iterator + 2 if iterator + 2 < len(listing) else 0xFFFFFFFF
            body = b""
            for name, attributes in batch:
                encoded = name.encode() + b"\0"
                if len(encoded) & 1:
                    encoded += b"\0"
                body += struct.pack(">I", attributes) + encoded
            return [self.reply(command, struct.pack(">II", following, len(batch)) + body)]
        raise AssertionError(f"unexpected command {command:#x}")


async def connect(handheld):
    link = NetSyncLink(handheld)
    await link.accept()
    return DlpClient(link)


BOOK = bytes(range(256)) * 10


def sample_card():
    return {"/PALM/Launcher/PalmReaderEN.prc": b"prc", "/PALM/Launcher/TheWizardOfOz.pdb": BOOK,
            "/Books/Mohicans.pdb": b"mohicans", "/DCIM/photo.jpg": b"jpg"}


def test_lists_volumes_and_folders(run):
    async def scenario():
        client = await connect(FakeCardHandheld(sample_card()))
        volume = await choose_volume(client)
        assert volume.label == "T3 CARD" and volume.info.filesystem == "vfat"
        assert volume.describe() == "T3 CARD: 64,512 K free of 65,536 K (vfat)"
        root = await list_directory(client, volume, "/")
        assert [(item.name, item.is_directory) for item in root] == [("Books", True), ("DCIM", True), ("PALM", True)]
        launcher = await list_directory(client, volume, "PALM/Launcher")
        assert [(item.name, item.size) for item in launcher] == [("PalmReaderEN.prc", 3), ("TheWizardOfOz.pdb", len(BOOK))]
        assert launcher[0].modified == datetime(2026, 11, 30, 12, 0)
    run(scenario)


def test_finds_files_anywhere_on_the_card(run):
    async def scenario():
        client = await connect(FakeCardHandheld(sample_card()))
        volume = await choose_volume(client)
        assert [item.path for item in await find_files(client, volume, "*.pdb")] == [
            "/Books/Mohicans.pdb", "/PALM/Launcher/TheWizardOfOz.pdb"]
        assert [item.path for item in await find_files(client, volume, "launch")] == ["/PALM/Launcher"]
    run(scenario)


def test_copies_files_off_and_onto_the_card_in_chunks(run):
    async def scenario():
        handheld = FakeCardHandheld(sample_card())
        client = await connect(handheld)
        volume = await choose_volume(client)
        progress = []
        assert await read_file(client, volume, "/PALM/Launcher/TheWizardOfOz.pdb", lambda done, total: progress.append(done)) == BOOK
        assert progress == [len(BOOK)]
        large = bytes(CHUNK_SIZE + 100)
        assert await write_file(client, volume, "/New/Folder/large.bin", large) == "/New/Folder/large.bin"
        assert handheld.files["/New/Folder/large.bin"] == large and handheld.write_sizes == [CHUNK_SIZE, 100]
        assert "/New/Folder" in handheld.directories
        assert await read_file(client, volume, "/New/Folder/large.bin") == large
    run(scenario)


def test_installs_into_the_handhelds_default_folder(run, tmp_path):
    book = tmp_path / "TheLastOfTheMohicans.pdb"
    book.write_bytes(b"book")

    async def scenario():
        handheld = FakeCardHandheld()
        client = await connect(handheld)
        volume = await choose_volume(client)
        assert await install_to_card(client, volume, [book]) == ["/PALM/Launcher/TheLastOfTheMohicans.pdb"]
        assert handheld.files["/PALM/Launcher/TheLastOfTheMohicans.pdb"] == b"book"
    run(scenario)


def test_no_card_is_reported(run):
    async def scenario():
        client = await connect(FakeCardHandheld(card=False))
        with pytest.raises(CardError, match="no expansion card"):
            await choose_volume(client)
    run(scenario)


def test_directory_entries_shift_sony_attributes_and_skip_padding():
    data = struct.pack(">II", 0xFFFFFFFF, 2) + struct.pack(">I", 0x00100000) + b"PALM\0\0" + struct.pack(">I", 0x20) + b"a.pdb\0"
    iterator, entries = parse_directory_entries(data)
    assert iterator == 0xFFFFFFFF
    assert [(entry.name, entry.is_directory) for entry in entries] == [("PALM", True), ("a.pdb", False)]


def test_card_browser_session_runs_operations_until_closed(run):
    from classicsync.gui.palm.service import EVENT_CARD_CLOSED, EVENT_CARD_CONNECTED, PalmService
    from classicsync.gui.settings import Settings
    from classicsync.palm.card import card_volumes

    events = []
    handheld = FakeCardHandheld(sample_card())
    service = PalmService(Settings(), lambda kind, payload: events.append((kind, payload)))
    service.transport_for = lambda device: handheld

    async def scenario():
        service.loop = asyncio.get_running_loop()
        service.open_card_session(object())
        session = asyncio.create_task(service._card_session(None))
        await asyncio.sleep(0)
        volumes = await asyncio.wrap_future(service.submit_card(card_volumes))
        service.close_card_session()
        await asyncio.wait_for(session, 5)
        return volumes

    volumes = run(scenario)
    assert [volume.label for volume in volumes] == ["T3 CARD"]
    assert [kind for kind, _payload in events] == [EVENT_CARD_CONNECTED, EVENT_CARD_CLOSED]
    assert events[-1][1] is None and service.card_operations is None


def test_install_queue_copies_card_files_during_hotsync(run, tmp_path):
    from classicsync.gui.palm.service import PalmService
    from classicsync.gui.settings import Settings

    queue = tmp_path / "Install" / "Card"
    queue.mkdir(parents=True)
    (queue / "Mohicans.pdb").write_bytes(b"book")
    handheld = FakeCardHandheld()
    service = PalmService(Settings(), lambda kind, payload: None)

    async def scenario():
        return await service._install_card_queue(await connect(handheld), queue)

    assert run(scenario) == ["Copied to card: /PALM/Launcher/Mohicans.pdb"]
    assert handheld.files["/PALM/Launcher/Mohicans.pdb"] == b"book" and not list(queue.iterdir())


def test_requests_use_hotsyncs_argument_forms(run):
    async def scenario():
        handheld = FakeCardHandheld(sample_card())
        client = await connect(handheld)
        volume = await choose_volume(client)
        await write_file(client, volume, "/a.txt", b"hi")
        return handheld.requests

    requests = {request[0]: request for request in run(scenario)}
    assert requests[0x55] == bytes.fromhex("55012000")
    assert requests[0x44][:6] == bytes.fromhex("4401a000000b") and requests[0x44][6:10] == bytes.fromhex("0001001f")
    assert requests[0x46][:6] == bytes.fromhex("460160000000")


def test_palm_os_card_errors_have_names():
    from classicsync.palm.dlp import DlpError
    assert str(DlpError(0x44, 0x2A08, "'/missing'")) == "vfs_file_open '/missing': file not found"


def test_accepts_volume_info_labelled_as_volume_size():
    from classicsync.palm.dlp import DlpCommand, decode_response
    t5_reply = bytes.fromhex("d9010000201c" "00000009" "76666174" "66617466" "6c696273" "00020002" "54464653" "00000000")
    arguments = decode_response(DlpCommand.VFS_VOLUME_INFO, t5_reply)
    assert arguments[0x20][4:8] == b"vfat"
    assert decode_response(DlpCommand.WRITE_RESOURCE, bytes.fromhex("af000000")) == {}
    with pytest.raises(ValueError):
        decode_response(DlpCommand.VFS_FILE_OPEN, t5_reply)


def test_removable_cards_come_before_the_internal_drive():
    from classicsync.palm.card import CardVolume
    from classicsync.palm.dlp import VolumeInfo

    def volume(ref, label, media):
        return CardVolume(ref, label, VolumeInfo(9, "vfat", "fatf", "libs", ref, ref, media), 0, 1024)
    internal, card = volume(2, "INTERNAL", "TFFS"), volume(3, "", "sdig")
    assert sorted([internal, card], key=lambda item: item.internal) == [card, internal]
    assert (card.name, internal.name) == ("SD card", "INTERNAL")


def test_an_empty_folder_lists_as_empty(run):
    async def scenario():
        handheld = FakeCardHandheld(sample_card())
        handheld.directories.add("/Empty")
        client = await connect(handheld)
        volume = await choose_volume(client)
        return await list_directory(client, volume, "/Empty"), [item.path for item in await find_files(client, volume, "*.pdb")]

    listing, found = run(scenario)
    assert listing == [] and found == ["/Books/Mohicans.pdb", "/PALM/Launcher/TheWizardOfOz.pdb"]
