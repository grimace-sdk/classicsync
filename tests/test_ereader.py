import base64
import struct
import zipfile

import pytest

from classicsync.convert.bitmap import Bitmap, read_png, write_png
from classicsync.convert.errors import Report
from classicsync.convert.html import read_html
from classicsync.convert.pml import write_pml
from classicsync.formats.ereader import (
    TEXT_RECORD_SIZE, EreaderBook, build_ebook, find_chapters, plain_text, read_ebook, split_text,
)
from classicsync.formats.pdb import read_pdb, write_pdb
from classicsync.palm.ereader import build_ereader

RED = (255, 0, 0)
BLUE = (0, 0, 255)


def pml(html):
    return write_pml(read_html(html.encode("utf-8"), Report()), Report())


def test_html_becomes_pml():
    book = pml("<h1>One</h1><p>Some <b>bold</b>, <i>slanted</i> and a \\ back\u2013slash \u0101 \u4e00</p>"
               "<h2>Sub</h2><ul><li>item</li></ul><p style='text-align:center'>middle</p>")
    assert book.text == (b"\\X0\\l\\BOne\\B\\l\\X0\n\n"
                         b"Some \\Bbold\\B, \\islanted\\i and a \\\\ back\\a150slash a \\U4e00\n\n"
                         b"\\X1\\BSub\\B\\X1\n\n"
                         b"\\a149 item\n\n"
                         b"\\cmiddle\n\\c\n\n")
    assert [(chapter.level, chapter.title) for chapter in find_chapters(book.text)] == [(0, "One"), (1, "Sub")]


def test_plain_text_decodes_escapes():
    assert plain_text(b"\\BA\\a150B\\\\C\\U00e9\nD\\B") == "A\u2013B\\C\u00e9 D"


def test_pictures_become_palette_png_records():
    bitmap = Bitmap(2, 1, [[RED, BLUE]])
    image = "data:image/png;base64," + base64.b64encode(write_png(bitmap)).decode()
    book = pml(f'<p>Look <img src="{image}"></p>')
    assert book.text == b'Look \\m="image1.png"\n\n'
    name, png = book.images[0]
    assert name == "image1.png" and png[25] == 3 and read_png(png).pixels == [[RED, BLUE]]


def test_text_splits_at_line_ends_outside_tags():
    text = (b"word " * 1000 + b"\n") * 3 + b'\\m="a b.png"' * 2000
    chunks = split_text(text)
    assert b"".join(chunks) == text
    assert all(len(chunk) <= TEXT_RECORD_SIZE for chunk in chunks)
    assert chunks[:3] == [b"word " * 1000 + b"\n"] * 3
    assert len(chunks) > 4 and all(chunk.startswith(b'\\m="') for chunk in chunks[3:])


def test_book_layout_matches_palm_reader_books():
    text = b"\\X0Intro\\X0\n\n" + b"x" * 9000 + b"\n\\Q=\"here\"\\X1Part\\X1\n\n"
    png = write_png(Bitmap(3, 2, [[RED] * 3] * 2))
    book = EreaderBook(text, "Title", "Author", images=[("cover.png", png)], chapters=find_chapters(text))
    database = build_ebook(book)
    assert (database.name, database.type, database.creator, database.attributes) == ("Title", "PNRd", "PPrs", 8)
    records = [record.data for record in database.records]
    words = struct.unpack(">66H", records[0])
    assert len(records) == 10 and words[:4] == (10, 0, 0, 25152)
    assert (words[6], words[7], words[10], words[11], words[16], words[20], words[21], words[22], words[26]) == (4, 2, 1, 1, 4, 7, 6, 8, 9)
    assert records[4] == b"\0\0\0\0Intro\0" and records[5][4:] == b"    Part\0"
    assert records[6] == struct.pack(">I", text.index(b'\\Q="here"')) + b"here\0"
    assert records[7][:4] == b"PNG " and struct.unpack_from(">HH", records[7], 58) == (3, 2) and records[7][62:] == png
    assert records[8] == b"Title\0Author\0\0\0\0"
    assert records[9] == b"".join(struct.pack(">H", len(chunk)) for chunk in split_text(text))
    parsed = read_ebook(read_pdb(write_pdb(database)))
    assert parsed.text == text and parsed.images == [("cover.png", png)] and (parsed.title, parsed.author) == ("Title", "Author")
    assert [(chapter.level, chapter.title) for chapter in parsed.chapters] == [(0, "Intro"), (1, "Part")]


def test_protected_books_are_refused():
    database = build_ebook(EreaderBook(b"text", "Locked"))
    database.records[0].data = struct.pack(">H", 4) + database.records[0].data[2:]
    with pytest.raises(ValueError, match="compression 4"):
        read_ebook(database)


NCX = ('<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap>'
       '<navPoint><navLabel><text>Opening</text></navLabel><content src="text/one.xhtml"/>'
       '<navPoint><navLabel><text>Later on</text></navLabel><content src="text/two.xhtml#later"/></navPoint>'
       '</navPoint></navMap></ncx>')
NAV = ('<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body>'
       '<nav epub:type="toc"><ol><li><a href="one.xhtml">Opening</a><ol><li><a href="two.xhtml#later">Later on</a></li>'
       '</ol></li></ol></nav></body></html>')


def write_epub(path, png, contents=None):
    toc = {"ncx": '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
           "nav": '<item id="nav" href="text/nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'}.get(contents, "")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                         '<rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
        archive.writestr("OEBPS/content.opf", '<package xmlns="http://www.idpf.org/2007/opf" '
                         'xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata><dc:title>A Book</dc:title>'
                         '<dc:creator>Someone</dc:creator></metadata><manifest>'
                         '<item id="one" href="text/one.xhtml" media-type="application/xhtml+xml"/>'
                         '<item id="two" href="text/two.xhtml" media-type="application/xhtml+xml"/>'
                         '<item id="art" href="images/art.png" media-type="image/png"/>' + toc +
                         '</manifest><spine toc="ncx"><itemref idref="one"/><itemref idref="two"/></spine></package>')
        archive.writestr("OEBPS/text/one.xhtml", '<?xml version="1.0"?><html><head><title>x</title></head><body>'
                         '<h1>Chapter 1</h1><p>First <img src="../images/art.png"/></p></body></html>')
        archive.writestr("OEBPS/text/two.xhtml", '<html><body><h1>Chapter 2</h1><p>Second</p><p id="later">Third</p></body></html>')
        archive.writestr("OEBPS/toc.ncx", NCX)
        archive.writestr("OEBPS/text/nav.xhtml", NAV)
        archive.writestr("OEBPS/images/art.png", png)


def test_epub_becomes_a_book(tmp_path):
    png = write_png(Bitmap(1, 1, [[(9, 9, 9)]]))
    write_epub(tmp_path / "book.epub", png)
    book, warnings = build_ereader(tmp_path / "book.epub")
    assert not warnings and (book.title, book.author) == ("A Book", "Someone")
    assert [chapter.title for chapter in book.chapters] == ["Chapter 1", "Chapter 2"]
    assert b'First \\m="image1.png"' in book.text and b"\\p\\X0" in book.text
    assert read_png(book.images[0][1]).pixels == [[(9, 9, 9)]]


@pytest.mark.parametrize("contents", ["ncx", "nav"])
def test_epub_contents_become_chapter_marks(tmp_path, contents):
    write_epub(tmp_path / "book.epub", write_png(Bitmap(1, 1, [[RED]])), contents)
    book, _ = build_ereader(tmp_path / "book.epub")
    assert [(chapter.level, chapter.title) for chapter in book.chapters] == [(0, "Opening"), (1, "Later on")]
    assert b"\\X0" not in book.text and b'\\C1="Later on"Third' in book.text


def test_pml_files_pass_through_with_their_pictures(tmp_path):
    png = write_png(Bitmap(1, 1, [[RED]]))
    (tmp_path / "cover.png").write_bytes(png)
    (tmp_path / "story.pml").write_bytes(b'\\m="cover.png"\\m="gone.png"\n\\x Start\\x\nText')
    book, warnings = build_ereader(tmp_path / "story.pml", author="Me")
    assert (book.title, book.author, book.images) == ("story", "Me", [("cover.png", png)])
    assert warnings == ["a missing picture (gone.png)"]
    assert [chapter.title for chapter in book.chapters] == ["Start"]
