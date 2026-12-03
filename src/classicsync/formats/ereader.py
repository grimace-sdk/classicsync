import re
import struct
import zlib
from dataclasses import dataclass, field
from datetime import datetime

from .pdb import PalmDatabase, PdbRecord

TYPE = "PNRd"
CREATOR = "PPrs"
ATTRIBUTE_BACKUP = 0x0008
COMPRESSION_ZLIB = 10
ENCODING_CP1252 = 25152
HEADER_CONSTANT = 2560
HEADER_WORDS = 66
TEXT_RECORD_SIZE = 8192
FIRST_UNIQUE_ID = 0x6F8000
NAME_LIMIT = 31
IMAGE_MAGIC = b"PNG "
IMAGE_HEADER = struct.Struct(">4s54sHH")
IMAGE_NAME_LIMIT = 31
ENCODING = "cp1252"
LEVEL_INDENT = "    "
CHAPTER_TITLE_LIMIT = 81
LINE_BREAKS = re.compile(r"[\r\n\t]+")

TAG = re.compile(rb'\\\\|\\(?:a\d{3}|U[0-9A-Fa-f]{4}|[XC][0-4]|S[pbd]|Fn|[A-Za-z])(?:="[^"]*")?')
CHAPTER = re.compile(rb'\\(X[0-4]|x)(.*?)\\\1|\\C([0-4])="([^"]*)"', re.DOTALL)
ANCHOR = re.compile(rb'\\Q="([^"]*)"')
IMAGE_REFERENCE = re.compile(rb'\\m="([^"]*)"')


@dataclass
class Chapter:
    offset: int
    level: int
    title: str


@dataclass
class EreaderBook:
    text: bytes
    title: str = ""
    author: str = ""
    copyright: str = ""
    publisher: str = ""
    isbn: str = ""
    images: list = field(default_factory=list)
    chapters: list = field(default_factory=list)


def plain_text(markup):
    def replace(match):
        tag = match.group(0)
        if tag == b"\\\\":
            return b"\\"
        if tag[1:2] == b"a":
            return bytes([int(tag[2:]) & 0xFF])
        if tag[1:2] == b"U":
            return chr(int(tag[2:], 16)).encode(ENCODING, errors="replace")
        return b""

    return LINE_BREAKS.sub(" ", TAG.sub(replace, markup).decode(ENCODING, errors="replace")).strip()


def find_chapters(text):
    chapters = []
    for match in CHAPTER.finditer(text):
        if match.group(1):
            level = 0 if match.group(1) == b"x" else int(match.group(1)[1:])
            title = plain_text(match.group(2))
        else:
            level = int(match.group(3))
            title = plain_text(match.group(4))
        if title:
            chapters.append(Chapter(match.start(), level, title))
    return chapters


def split_text(text, size=TEXT_RECORD_SIZE):
    chunks = []
    while len(text) > size:
        window = text[:size]
        cut = window.rfind(b"\n") + 1 or window.rfind(b" ") + 1 or size
        for tag in TAG.finditer(text):
            if tag.start() >= cut:
                break
            if cut < tag.end():
                cut = tag.start() or size
                break
        chunks.append(text[:cut])
        text = text[cut:]
    chunks.append(text)
    return chunks


def database_name(title):
    ascii_title = "".join(character if 0x20 <= ord(character) <= 0x7E else "_" for character in title).strip()
    return ascii_title[:NAME_LIMIT] or "eBook"


def encode(text):
    return text.encode(ENCODING, errors="replace")


def image_record(name, png):
    width, height = struct.unpack_from(">II", png, 16)
    return IMAGE_HEADER.pack(IMAGE_MAGIC, encode(name)[:IMAGE_NAME_LIMIT], width, height) + png


def header_record(text_count, chapter_count, link_count, image_count):
    non_text = 1 + text_count
    link_offset = non_text + chapter_count
    image_offset = link_offset + link_count
    metadata_offset = image_offset + image_count
    last_data = metadata_offset + 1
    words = [0] * HEADER_WORDS
    words[0] = COMPRESSION_ZLIB
    words[3] = ENCODING_CP1252
    words[6] = non_text
    words[7] = chapter_count
    words[10] = image_count
    words[11] = link_count
    words[12] = 1
    words[16] = non_text
    words[17] = HEADER_CONSTANT
    words[18] = non_text
    words[19] = non_text
    words[20] = image_offset
    words[21] = link_offset
    words[22] = metadata_offset
    words[23] = metadata_offset
    words[24] = last_data
    words[25] = last_data
    words[26] = last_data
    words[27] = 1
    return struct.pack(f">{HEADER_WORDS}H", *words)


def build_ebook(book):
    chunks = split_text(book.text)
    chapters = book.chapters or find_chapters(book.text)
    anchors = [(match.start(), match.group(1)) for match in ANCHOR.finditer(book.text)]
    records = [header_record(len(chunks), len(chapters), len(anchors), len(book.images))]
    records += [zlib.compress(chunk, 9) for chunk in chunks]
    records += [struct.pack(">I", chapter.offset) + encode((LEVEL_INDENT * chapter.level + chapter.title)[:CHAPTER_TITLE_LIMIT]) + b"\0" for chapter in chapters]
    records += [struct.pack(">I", offset) + name + b"\0" for offset, name in anchors]
    records += [image_record(name, png) for name, png in book.images]
    records.append(b"".join(encode(value) + b"\0" for value in (book.title, book.author, book.copyright, book.publisher, book.isbn)))
    records.append(b"".join(struct.pack(">H", len(chunk)) for chunk in chunks))
    now = datetime.now().replace(microsecond=0)
    return PalmDatabase(database_name(book.title), TYPE, CREATOR, ATTRIBUTE_BACKUP, 0, now, now,
                        records=[PdbRecord(data, 0, FIRST_UNIQUE_ID + index) for index, data in enumerate(records)])


def missing_images(book):
    names = {name for name, _ in book.images}
    return sorted({name.decode(ENCODING, errors="replace") for name in IMAGE_REFERENCE.findall(book.text)} - names)


def read_ebook(database):
    if (database.type, database.creator) != (TYPE, CREATOR):
        raise ValueError(f"{database.name} is not an eReader book")
    words = struct.unpack_from(f">{HEADER_WORDS}H", database.records[0].data)
    if words[0] != COMPRESSION_ZLIB:
        raise ValueError(f"{database.name} uses compression {words[0]}, only unprotected zlib books are supported")
    records = [record.data for record in database.records]
    text = b"".join(zlib.decompress(data) for data in records[1:words[6]])
    chapters = []
    for data in records[words[16]:words[16] + words[7]]:
        title = data[4:].split(b"\0")[0].decode(ENCODING, errors="replace")
        level = (len(title) - len(title.lstrip(" "))) // len(LEVEL_INDENT)
        chapters.append(Chapter(struct.unpack_from(">I", data)[0], level, title.strip()))
    images = []
    for data in records[words[20]:words[20] + words[10]]:
        _magic, name, _width, _height = IMAGE_HEADER.unpack_from(data)
        images.append((name.split(b"\0")[0].decode(ENCODING, errors="replace"), data[IMAGE_HEADER.size:]))
    metadata = [value.decode(ENCODING, errors="replace") for value in records[words[22]].split(b"\0")] if words[12] else []
    metadata += [""] * 5
    return EreaderBook(text, *metadata[:5], images=images, chapters=chapters)
