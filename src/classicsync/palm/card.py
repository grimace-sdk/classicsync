import fnmatch
import posixpath
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..i18n import N_, _
from .dlp import VFS_MODE_PUT, DlpError, VolumeInfo

CHUNK_SIZE = 0x10000
ROOT = "/"
LAUNCHER_DIRECTORY = "/PALM/Launcher"
WILDCARDS = set("*?[")
INTERNAL_MEDIA = "TFFS"
MEDIA_NAMES = {
    "sdig": N_("SD card"),
    "mstk": N_("Memory Stick"),
    "cfsh": N_("CompactFlash card"),
    "mmcd": N_("MultiMediaCard"),
    INTERNAL_MEDIA: N_("Internal drive"),
}
UNKNOWN_MEDIA = N_("Card")


class CardError(ValueError):
    pass


@dataclass
class CardVolume:
    ref: int
    label: str
    info: VolumeInfo
    used: int
    total: int

    @property
    def name(self):
        return self.label or _(MEDIA_NAMES.get(self.info.media_type, UNKNOWN_MEDIA))

    @property
    def internal(self):
        return self.info.media_type == INTERNAL_MEDIA

    def describe(self):
        name = self.name
        return _("{name}: {free:,} K free of {total:,} K ({filesystem})").format(
            name=name, free=(self.total - self.used) // 1024, total=self.total // 1024, filesystem=self.info.filesystem.strip())


@dataclass
class CardFile:
    path: str
    is_directory: bool
    size: int = 0
    modified: datetime = None

    @property
    def name(self):
        return posixpath.basename(self.path)


def card_path(path):
    return posixpath.normpath(posixpath.join(ROOT, path.replace("\\", "/")))


async def card_volumes(client):
    volumes = []
    for ref in await client.volume_refs():
        info = await client.volume_info(ref)
        try:
            label = await client.volume_label(ref)
        except DlpError:
            label = ""
        used, total = await client.volume_size(ref)
        volumes.append(CardVolume(ref, label, info, used, total))
    return sorted(volumes, key=lambda volume: volume.internal)


async def choose_volume(client, number=1):
    volumes = await card_volumes(client)
    if not volumes:
        raise CardError(_("no expansion card in the handheld"))
    if not 1 <= number <= len(volumes):
        raise CardError(_("the handheld has {count} card volumes; choose 1 to {count}").format(count=len(volumes)))
    return volumes[number - 1]


async def file_details(client, volume, path):
    file_ref = await client.open_file(volume.ref, path)
    try:
        return await client.file_size(file_ref), await client.file_modified(file_ref)
    finally:
        await client.close_file(file_ref)


async def list_directory(client, volume, path=ROOT, details=True):
    path = card_path(path)
    directory_ref = await client.open_file(volume.ref, path)
    try:
        entries = await client.directory_entries(directory_ref)
    finally:
        await client.close_file(directory_ref)
    files = []
    for entry in entries:
        item = CardFile(posixpath.join(path, entry.name), entry.is_directory)
        if details and not item.is_directory:
            try:
                item.size, item.modified = await file_details(client, volume, item.path)
            except DlpError:
                pass
        files.append(item)
    return sorted(files, key=lambda item: (not item.is_directory, item.name.lower()))


def name_matches(name, pattern):
    pattern = pattern.lower()
    if WILDCARDS & set(pattern):
        return fnmatch.fnmatchcase(name.lower(), pattern)
    return pattern in name.lower()


async def find_files(client, volume, pattern, path=ROOT, progress=None):
    found = []
    pending = [card_path(path)]
    while pending:
        directory = pending.pop(0)
        if progress:
            progress(directory)
        for item in await list_directory(client, volume, directory, details=False):
            if item.is_directory:
                pending.append(item.path)
            if name_matches(item.name, pattern):
                if not item.is_directory:
                    try:
                        item.size, item.modified = await file_details(client, volume, item.path)
                    except DlpError:
                        pass
                found.append(item)
    return found


async def read_file(client, volume, path, progress=None):
    file_ref = await client.open_file(volume.ref, card_path(path))
    try:
        size = await client.file_size(file_ref)
        data = b""
        while len(data) < size:
            data += await client.read_file_chunk(file_ref, min(CHUNK_SIZE, size - len(data)))
            if progress:
                progress(len(data), size)
        return data
    finally:
        await client.close_file(file_ref)


async def make_directories(client, volume, path):
    current = ROOT
    for part in card_path(path).split("/")[1:]:
        current = posixpath.join(current, part)
        try:
            await client.create_directory(volume.ref, current)
        except DlpError:
            pass


async def write_file(client, volume, path, data, progress=None):
    path = card_path(path)
    await make_directories(client, volume, posixpath.dirname(path))
    file_ref = await client.open_file(volume.ref, path, VFS_MODE_PUT)
    try:
        for start in range(0, len(data), CHUNK_SIZE):
            chunk = data[start:start + CHUNK_SIZE]
            await client.write_file_chunk(file_ref, chunk)
            if progress:
                progress(start + len(chunk), len(data))
    finally:
        await client.close_file(file_ref)
    return path


async def delete_path(client, volume, path):
    await client.delete_file(volume.ref, card_path(path))


async def install_directory(client, volume, file_name):
    extension = Path(file_name).suffix.lower()
    try:
        return await client.default_directory(volume.ref, extension) or LAUNCHER_DIRECTORY
    except DlpError:
        return LAUNCHER_DIRECTORY


async def install_to_card(client, volume, paths, progress=None):
    installed = []
    for path in paths:
        path = Path(path)
        directory = await install_directory(client, volume, path.name)
        if progress:
            progress(path.name)
        installed.append(await write_file(client, volume, posixpath.join(directory, path.name), path.read_bytes()))
    return installed
