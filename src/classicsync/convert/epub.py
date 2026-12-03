import io
import posixpath
import zipfile
from urllib.parse import unquote, urldefrag
from xml.etree import ElementTree

from .document import Document
from .errors import ConversionError
from .html import DocumentBuilder
from .text import decode_text

CONTAINER = "META-INF/container.xml"
ENCRYPTION = "META-INF/encryption.xml"
CONTAINER_NAMESPACE = "{urn:oasis:names:tc:opendocument:xmlns:container}"
OPF_NAMESPACE = "{http://www.idpf.org/2007/opf}"
DC_NAMESPACE = "{http://purl.org/dc/elements/1.1/}"
ENCRYPTION_NAMESPACE = "{http://www.w3.org/2001/04/xmlenc#}"
NCX_NAMESPACE = "{http://www.daisy.org/z3986/2005/ncx/}"
XHTML_NAMESPACE = "{http://www.w3.org/1999/xhtml}"
OPS_TYPE = "{http://www.idpf.org/2007/ops}type"
HTML_TYPES = {"application/xhtml+xml", "text/html"}
MAX_CHAPTER_LEVEL = 4


def archive_path(base, href):
    return posixpath.normpath(posixpath.join(posixpath.dirname(base), unquote(urldefrag(href)[0])))


def encrypted_paths(archive):
    if ENCRYPTION not in archive.namelist():
        return set()
    root = ElementTree.fromstring(archive.read(ENCRYPTION))
    return {reference.get("URI", "") for reference in root.iter(f"{ENCRYPTION_NAMESPACE}CipherReference")}


def metadata_text(package, name):
    element = package.find(f"{OPF_NAMESPACE}metadata/{DC_NAMESPACE}{name}")
    return " ".join((element.text or "").split()) if element is not None else ""


def ncx_entries(path, parent, level=0):
    entries = []
    for point in parent.findall(f"{NCX_NAMESPACE}navPoint"):
        label = point.find(f"{NCX_NAMESPACE}navLabel/{NCX_NAMESPACE}text")
        content = point.find(f"{NCX_NAMESPACE}content")
        title = " ".join((label.text or "").split()) if label is not None else ""
        if title and content is not None:
            entries.append((level, title, archive_path(path, content.get("src", "")), urldefrag(content.get("src", ""))[1]))
        entries += ncx_entries(path, point, level + 1)
    return entries


def nav_entries(path, parent, level=0):
    entries = []
    for item in parent.findall(f"{XHTML_NAMESPACE}li"):
        link = item.find(f"{XHTML_NAMESPACE}a")
        if link is not None:
            title = " ".join("".join(link.itertext()).split())
            href = link.get("href", "")
            if title and href:
                entries.append((level, title, archive_path(path, href), urldefrag(href)[1]))
        for child in item.findall(f"{XHTML_NAMESPACE}ol"):
            entries += nav_entries(path, child, level + 1)
    return entries


def table_of_contents(archive, package, manifest, package_path):
    spine = package.find(f"{OPF_NAMESPACE}spine")
    ncx = manifest.get(spine.get("toc") if spine is not None else None)
    try:
        if ncx is not None:
            path = archive_path(package_path, ncx.get("href", ""))
            navigation = ElementTree.fromstring(archive.read(path)).find(f"{NCX_NAMESPACE}navMap")
            return ncx_entries(path, navigation) if navigation is not None else []
        for item in manifest.values():
            if "nav" in (item.get("properties") or "").split():
                path = archive_path(package_path, item.get("href", ""))
                root = ElementTree.fromstring(archive.read(path))
                for nav in root.iter(f"{XHTML_NAMESPACE}nav"):
                    if nav.get(OPS_TYPE) == "toc":
                        return [entry for ordered in nav.findall(f"{XHTML_NAMESPACE}ol") for entry in nav_entries(path, ordered)]
    except (KeyError, ElementTree.ParseError):
        pass
    return []


def read_part(archive, path, report):
    def load_image(source):
        try:
            return archive.read(archive_path(path, source))
        except KeyError:
            return None

    builder = DocumentBuilder(report, load_image)
    builder.feed(decode_text(archive.read(path)))
    builder.close()
    return builder.result(), builder.anchors


def read_epub(data, report):
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        container = ElementTree.fromstring(archive.read(CONTAINER))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as error:
        raise ConversionError(f"not an EPUB ({error})") from error
    rootfile = container.find(f"{CONTAINER_NAMESPACE}rootfiles/{CONTAINER_NAMESPACE}rootfile")
    if rootfile is None:
        raise ConversionError("the EPUB has no package file")
    package_path = rootfile.get("full-path", "")
    package = ElementTree.fromstring(archive.read(package_path))
    manifest = {item.get("id"): item for item in package.iter(f"{OPF_NAMESPACE}item")}
    encrypted = encrypted_paths(archive)
    document = Document(title=metadata_text(package, "title"), author=metadata_text(package, "creator"))
    contents = table_of_contents(archive, package, manifest, package_path)
    pending = []
    for reference in package.iter(f"{OPF_NAMESPACE}itemref"):
        item = manifest.get(reference.get("idref"))
        if item is None or item.get("media-type") not in HTML_TYPES:
            continue
        path = archive_path(package_path, item.get("href", ""))
        if path in encrypted:
            raise ConversionError("the EPUB is protected with DRM")
        try:
            part, anchors = read_part(archive, path, report)
        except KeyError:
            report.lost(f"a missing chapter ({path})")
            continue
        marks = [(anchors.get(fragment, 0), (min(level, MAX_CHAPTER_LEVEL), title))
                 for level, title, target, fragment in contents if target == path]
        paragraphs = []
        for index, paragraph in enumerate(part.paragraphs):
            pending += [chapter for position, chapter in marks if position == index]
            if paragraph.runs:
                paragraph.chapters = pending
                pending = []
                paragraphs.append(paragraph)
        pending += [chapter for position, chapter in marks if position >= len(part.paragraphs)]
        if not paragraphs:
            continue
        if document.paragraphs:
            paragraphs[0].page_break_before = True
        document.paragraphs.extend(paragraphs)
    if not document.paragraphs:
        raise ConversionError("the EPUB has no readable text")
    return document
