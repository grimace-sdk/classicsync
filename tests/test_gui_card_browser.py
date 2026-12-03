import asyncio
import concurrent.futures
from types import SimpleNamespace

import pytest

wx = pytest.importorskip("wx")

from test_palm_card import FakeCardHandheld, connect, sample_card  # noqa: E402

from classicsync.gui.palm.card_browser import CardBrowser  # noqa: E402


@pytest.fixture(scope="module")
def app():
    application = wx.App(False)
    yield application
    application.Destroy()


class FakeCardService:
    def __init__(self, handheld):
        self.loop = asyncio.new_event_loop()
        self.client = self.loop.run_until_complete(connect(handheld))
        self.listener = None

    def open_card_session(self, listener):
        self.listener = listener

    def close_card_session(self):
        self.listener = None

    def submit_card(self, operation):
        future = concurrent.futures.Future()
        try:
            future.set_result(self.loop.run_until_complete(operation(self.client)))
        except Exception as error:
            future.set_exception(error)
        return future


def names(browser):
    return [browser.list.GetItemText(index) for index in range(browser.list.GetItemCount())]


def test_browses_and_searches_the_card(app, tmp_path):
    handheld = FakeCardHandheld(sample_card())
    service = FakeCardService(handheld)
    manager = SimpleNamespace(service=service, card_browser=None)
    browser = CardBrowser(manager)
    assert service.listener is browser and not browser.list.IsEnabled()
    browser.connected_to(service.client)
    app.ProcessPendingEvents()
    assert names(browser) == ["Books", "DCIM", "PALM"]
    assert browser.status.GetLabel().startswith("T3 CARD:")
    browser.open_folder("/PALM/Launcher")
    app.ProcessPendingEvents()
    assert names(browser) == ["PalmReaderEN.prc", "TheWizardOfOz.pdb"] and browser.address.GetValue() == "/PALM/Launcher"
    book = tmp_path / "New.pdb"
    book.write_bytes(b"new")
    browser.copy_to_card([str(book)])
    app.ProcessPendingEvents()
    app.ProcessPendingEvents()
    assert handheld.files["/PALM/Launcher/New.pdb"] == b"new" and "New.pdb" in names(browser)
    browser.open_folder("/")
    app.ProcessPendingEvents()
    browser.search.SetValue("*.pdb")
    browser.on_search(None)
    app.ProcessPendingEvents()
    assert names(browser) == ["/Books/Mohicans.pdb", "/PALM/Launcher/New.pdb", "/PALM/Launcher/TheWizardOfOz.pdb"]
    browser.disconnected("the handheld disconnected")
    assert browser.list.GetItemCount() == 0 and "reconnect" in browser.status.GetLabel()
    browser.Close()
    assert service.listener is None and manager.card_browser is None
