from pathlib import Path

from ..convert import FORMATS, ConversionError
from ..convert.document import Document
from ..convert.epub import read_epub
from ..convert.errors import Report
from ..convert.pml import write_pml
from ..convert.registry import DOCUMENT, resolve_source
from ..formats.ereader import EreaderBook, find_chapters, missing_images

PML_SUFFIX = ".pml"
EPUB_SUFFIX = ".epub"


def read_document(path, report):
    if path.suffix.lower() == EPUB_SUFFIX:
        return read_epub(path.read_bytes(), report)
    data, source = resolve_source(str(path), None)
    format = FORMATS[source]
    if format.kind != DOCUMENT or format.reader is None:
        raise ConversionError(f"{path.name} is not a document ({format.description})")
    return format.reader(data, report)


def pml_images(path, text):
    images = []
    for name in missing_images(EreaderBook(text)):
        image = path.parent / name
        if image.is_file():
            images.append((name, image.read_bytes()))
    return images


def build_ereader(source, title=None, author=None):
    path = Path(source).expanduser()
    report = Report()
    if path.suffix.lower() == PML_SUFFIX:
        text = path.read_bytes()
        document = Document()
        images = pml_images(path, text)
    else:
        document = read_document(path, report)
        pml = write_pml(document, report)
        text, images = pml.text, pml.images
    book = EreaderBook(text, title or document.title or path.stem, author or document.author, images=images,
                       chapters=find_chapters(text))
    for name in missing_images(book):
        report.lost(f"a missing picture ({name})")
    return book, report.warnings
