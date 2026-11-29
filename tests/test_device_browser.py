from types import SimpleNamespace

import pytest

wx = pytest.importorskip("wx")

from classicsync.gui.common.device_browser import DeviceBrowser  # noqa: E402


@pytest.fixture(scope="module")
def app():
    application = wx.App(False)
    yield application
    application.Destroy()


def make_browser():
    frame = wx.Frame(None)
    browser = DeviceBrowser(frame, SimpleNamespace(), "My Pocket PC")
    pending = []
    browser.run = lambda operation, on_success=None, on_error=None: pending.append(on_success)
    return frame, browser, pending


def listing(*names):
    return [SimpleNamespace(name=name, is_directory=True, size=0, last_write_time=None) for name in names], None


def test_folder_changes_only_when_its_listing_arrives(app):
    frame, browser, pending = make_browser()
    browser.navigate("\\My Documents")
    assert browser.folder == "\\"
    pending.pop()(listing("Templates"))
    assert browser.folder == "\\My Documents"
    frame.Destroy()


def test_a_superseded_listing_is_ignored(app):
    frame, browser, pending = make_browser()
    browser.navigate("\\Windows")
    browser.navigate("\\My Documents")
    show_windows, show_documents = pending
    show_documents(listing("Templates"))
    show_windows(listing("Fonts"))
    assert browser.folder == "\\My Documents"
    assert [entry.name for entry in browser.entries] == ["Templates"]
    frame.Destroy()
