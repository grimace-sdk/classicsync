import struct
import unicodedata
import zlib
from dataclasses import dataclass, field

from .bitmap import PNG_SIGNATURE, Bitmap, png_chunk

ENCODING = "cp1252"
TAB = "    "
BULLET = "\\a149 "
PARAGRAPH_END = "\n\n"
CHAPTER_LEVELS = 5
MAX_IMAGE_BYTES = 60000
PALETTE_SIZE = 256
COLOUR_TYPE_GRAY = 0
COLOUR_TYPE_PALETTE = 3
ALIGNMENT_TAGS = {"center": "\\c", "right": "\\r"}
TOGGLES = (("bold", "\\B"), ("italic", "\\i"), ("underline", "\\u"), ("strike", "\\o"), ("superscript", "\\Sp"),
           ("subscript", "\\Sb"))
LARGE_FONT = "\\l"


@dataclass
class PmlBook:
    text: bytes
    images: list = field(default_factory=list)


def escape_character(character):
    code = ord(character)
    if character == "\\":
        return "\\\\"
    if 32 <= code < 127 or character == "\n":
        return character
    if character == "\t":
        return TAB
    if code < 32:
        return ""
    try:
        return f"\\a{character.encode(ENCODING)[0]:03d}"
    except UnicodeEncodeError:
        pass
    plain = unicodedata.normalize("NFKD", character).encode("ascii", errors="ignore").decode("ascii")
    if plain:
        return "".join(escape_character(part) for part in plain)
    return f"\\U{code:04x}" if code <= 0xFFFF else "?"


def escape(text):
    return "".join(escape_character(character) for character in text)


def chapter_mark(level, title):
    quoted = escape(title).replace('"', "'")
    return f'\\C{min(level, CHAPTER_LEVELS - 1)}="{quoted}"'


def png_bytes(width, height, colour_type, rows, palette=None):
    raw = bytearray()
    for row in rows:
        raw.append(0)
        raw.extend(row)
    header = struct.pack(">IIBBBBB", width, height, 8, colour_type, 0, 0, 0)
    chunks = png_chunk(b"IHDR", header)
    if palette:
        chunks += png_chunk(b"PLTE", b"".join(bytes(colour) for colour in palette))
    return PNG_SIGNATURE + chunks + png_chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + png_chunk(b"IEND", b"")


def gray(red, green, blue):
    return (red * 299 + green * 587 + blue * 114) // 1000


def reader_png(bitmap, report):
    colours = sorted({colour for row in bitmap.pixels for colour in row})
    if bitmap.is_grayscale():
        rows = [bytes(red for red, _, _ in row) for row in bitmap.pixels]
        return png_bytes(bitmap.width, bitmap.height, COLOUR_TYPE_GRAY, rows)
    if len(colours) <= PALETTE_SIZE:
        index = {colour: position for position, colour in enumerate(colours)}
        rows = [bytes(index[colour] for colour in row) for row in bitmap.pixels]
        return png_bytes(bitmap.width, bitmap.height, COLOUR_TYPE_PALETTE, rows, colours)
    report.lost("colour in pictures with more than 256 colours (they become gray)")
    rows = [bytes(gray(*colour) for colour in row) for row in bitmap.pixels]
    return png_bytes(bitmap.width, bitmap.height, COLOUR_TYPE_GRAY, rows)


def halve(bitmap):
    rows = [row[::2] for row in bitmap.pixels[::2]]
    return Bitmap(len(rows[0]), len(rows), rows)


def image_record(bitmap, report):
    png = reader_png(bitmap, report)
    while len(png) > MAX_IMAGE_BYTES and bitmap.width > 1 and bitmap.height > 1:
        report.lost("size of pictures too big for the reader (they are scaled down)")
        bitmap = halve(bitmap)
        png = reader_png(bitmap, report)
    return png


class PmlWriter:
    def __init__(self, document, report):
        self.document = document
        self.report = report
        self.images = []
        levels = [paragraph.heading_level for paragraph in document.paragraphs if paragraph.heading_level and paragraph.text().strip()]
        self.top_level = min(levels) if levels else 0
        self.marked = any(paragraph.chapters for paragraph in document.paragraphs)
        self.number = 0

    def picture(self, picture):
        name = f"image{len(self.images) + 1}.png"
        self.images.append((name, image_record(picture.bitmap, self.report)))
        return f'\\m="{name}"'

    def runs(self, paragraph):
        parts = []
        open_tags = set()
        for run in paragraph.runs:
            if run.picture is not None:
                parts.append(self.picture(run.picture))
                continue
            for attribute, tag in TOGGLES:
                wanted = getattr(run.format, attribute)
                if wanted != (tag in open_tags):
                    parts.append(tag)
                    open_tags ^= {tag}
            parts.append(escape(run.text))
        parts.extend(tag for _, tag in TOGGLES if tag in open_tags)
        return "".join(parts)

    def paragraph(self, paragraph):
        content = self.runs(paragraph).strip(" ")
        if paragraph.list_kind == "number":
            self.number += 1
            content = f"{self.number}. {content}"
        else:
            self.number = 0
            if paragraph.list_kind:
                content = BULLET + content
        level = paragraph.heading_level - self.top_level if paragraph.heading_level else -1
        if 0 <= level < CHAPTER_LEVELS and paragraph.text().strip():
            content = content.replace("\n", " ")
            if level == 0:
                content = LARGE_FONT + content + LARGE_FONT
            if not self.marked:
                content = f"\\X{level}{content}\\X{level}"
        alignment = ALIGNMENT_TAGS.get(paragraph.alignment)
        if alignment:
            content = f"{alignment}{content}\n{alignment}"
        content = "".join(chapter_mark(*chapter) for chapter in paragraph.chapters) + content
        if paragraph.page_break_before:
            content = "\\p" + content
        return content + PARAGRAPH_END

    def write(self):
        if any(paragraph.left_indent or paragraph.first_line_indent for paragraph in self.document.paragraphs):
            self.report.lost("indents")
        if any(run.format.font or run.format.size_half_points or run.format.colour
               for paragraph in self.document.paragraphs for run in paragraph.runs):
            self.report.lost("fonts, sizes and colours")
        text = "".join(self.paragraph(paragraph) for paragraph in self.document.paragraphs)
        return PmlBook(text.encode("ascii"), self.images)


def write_pml(document, report):
    return PmlWriter(document, report).write()
