import posixpath
from pathlib import Path

import wx

from ...i18n import _
from ...palm.card import ROOT, card_volumes, find_files, install_to_card, list_directory, read_file, write_file

COLUMN_NAME = 0
COLUMN_SIZE = 1
COLUMN_MODIFIED = 2
IMAGE_FOLDER = 0
IMAGE_FILE = 1
ICON_SIZE = 16


class FileDrop(wx.FileDropTarget):
    def __init__(self, browser):
        super().__init__()
        self.browser = browser

    def OnDropFiles(self, x, y, filenames):
        wx.CallAfter(self.browser.copy_to_card, filenames)
        return True


class CardBrowser(wx.Frame):
    def __init__(self, manager):
        super().__init__(None, title=_("Expansion Card"), size=(640, 440))
        self.manager = manager
        self.service = manager.service
        self.volumes = []
        self.volume = None
        self.folder = ROOT
        self.items = []
        self.searching = False
        self.busy = False

        panel = wx.Panel(self)
        self.status = wx.StaticText(panel, label=_("Press the HotSync button on the cradle to open the handheld's expansion card."))
        self.volume_choice = wx.Choice(panel)
        self.up_button = wx.Button(panel, label=_("&Up"))
        self.address = wx.TextCtrl(panel, style=wx.TE_PROCESS_ENTER)
        self.search = wx.SearchCtrl(panel, style=wx.TE_PROCESS_ENTER)
        self.search.SetDescriptiveText(_("Find on card"))
        self.list = wx.ListCtrl(panel, style=wx.LC_REPORT | wx.BORDER_SUNKEN)
        self.list.InsertColumn(COLUMN_NAME, _("Name"), width=320)
        self.list.InsertColumn(COLUMN_SIZE, _("Size"), wx.LIST_FORMAT_RIGHT, width=100)
        self.list.InsertColumn(COLUMN_MODIFIED, _("Modified"), width=140)
        images = wx.ImageList(ICON_SIZE, ICON_SIZE)
        images.Add(wx.ArtProvider.GetBitmap(wx.ART_FOLDER, wx.ART_LIST, (ICON_SIZE, ICON_SIZE)))
        images.Add(wx.ArtProvider.GetBitmap(wx.ART_NORMAL_FILE, wx.ART_LIST, (ICON_SIZE, ICON_SIZE)))
        self.list.AssignImageList(images, wx.IMAGE_LIST_SMALL)
        self.list.SetDropTarget(FileDrop(self))
        self.copy_off_button = wx.Button(panel, label=_("Copy to &Computer..."))
        self.copy_on_button = wx.Button(panel, label=_("Copy to C&ard..."))
        self.install_button = wx.Button(panel, label=_("&Install to Card..."))
        self.folder_button = wx.Button(panel, label=_("&New Folder..."))
        self.delete_button = wx.Button(panel, label=_("&Delete"))
        self.refresh_button = wx.Button(panel, label=_("&Refresh"))

        navigation = wx.BoxSizer(wx.HORIZONTAL)
        navigation.Add(self.volume_choice, 0, wx.RIGHT, 6)
        navigation.Add(self.up_button, 0, wx.RIGHT, 6)
        navigation.Add(self.address, 1, wx.RIGHT, 6)
        navigation.Add(self.search, 0)
        buttons = wx.WrapSizer(wx.HORIZONTAL)
        for button in (self.copy_off_button, self.copy_on_button, self.install_button, self.folder_button, self.delete_button,
                       self.refresh_button):
            buttons.Add(button, 0, wx.RIGHT | wx.TOP, 6)
        layout = wx.BoxSizer(wx.VERTICAL)
        layout.Add(self.status, 0, wx.EXPAND | wx.ALL, 8)
        layout.Add(navigation, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        layout.Add(self.list, 1, wx.EXPAND | wx.ALL, 8)
        layout.Add(buttons, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        panel.SetSizer(layout)

        self.volume_choice.Bind(wx.EVT_CHOICE, self.on_volume)
        self.up_button.Bind(wx.EVT_BUTTON, lambda event: self.open_folder(posixpath.dirname(self.folder)))
        self.address.Bind(wx.EVT_TEXT_ENTER, lambda event: self.open_folder(self.address.GetValue()))
        self.search.Bind(wx.EVT_TEXT_ENTER, self.on_search)
        self.search.Bind(wx.EVT_SEARCHCTRL_SEARCH_BTN, self.on_search)
        self.search.Bind(wx.EVT_SEARCHCTRL_CANCEL_BTN, lambda event: self.open_folder(self.folder))
        self.list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self.on_activated)
        self.list.Bind(wx.EVT_LIST_ITEM_SELECTED, lambda event: self.update_controls())
        self.list.Bind(wx.EVT_LIST_ITEM_DESELECTED, lambda event: self.update_controls())
        self.copy_off_button.Bind(wx.EVT_BUTTON, self.on_copy_off)
        self.copy_on_button.Bind(wx.EVT_BUTTON, self.on_copy_on)
        self.install_button.Bind(wx.EVT_BUTTON, self.on_install)
        self.folder_button.Bind(wx.EVT_BUTTON, self.on_new_folder)
        self.delete_button.Bind(wx.EVT_BUTTON, self.on_delete)
        self.refresh_button.Bind(wx.EVT_BUTTON, lambda event: self.open_folder(self.folder))
        self.Bind(wx.EVT_CLOSE, self.on_close)
        self.connected = False
        self.update_controls()
        self.service.open_card_session(self)
        self.CentreOnScreen()

    def update_controls(self):
        ready = self.connected and self.volume is not None and not self.busy
        selected = self.selected_items()
        for control in (self.volume_choice, self.address, self.search, self.list, self.copy_on_button, self.install_button,
                        self.folder_button, self.refresh_button):
            control.Enable(ready)
        self.up_button.Enable(ready and (self.folder != ROOT or self.searching))
        self.copy_off_button.Enable(ready and any(not item.is_directory for item in selected))
        self.delete_button.Enable(ready and bool(selected))

    def run(self, status, operation, finished):
        self.busy = True
        self.status.SetLabel(status)
        self.update_controls()

        def done(future):
            wx.CallAfter(self.finished, future, finished)
        self.service.submit_card(operation).add_done_callback(done)

    def finished(self, future, callback):
        if not self:
            return
        self.busy = False
        error = future.exception()
        if error:
            self.status.SetLabel(_("Error: {error}").format(error=error))
        else:
            callback(future.result())
        self.update_controls()

    def connected_to(self, client):
        self.connected = True

        async def read(client):
            return await card_volumes(client)
        self.run(_("Reading the expansion card..."), read, self.show_volumes)

    def disconnected(self, error):
        self.connected = False
        self.volume = None
        self.list.DeleteAllItems()
        if error:
            self.status.SetLabel(_("The connection ended: {error}. Press the HotSync button to reconnect.").format(error=error))
        else:
            self.status.SetLabel(_("Press the HotSync button on the cradle to open the handheld's expansion card."))
        self.update_controls()

    def show_volumes(self, volumes):
        self.volumes = volumes
        self.volume_choice.Set([volume.name for volume in volumes])
        if not volumes:
            self.status.SetLabel(_("There is no expansion card in the handheld."))
            return
        self.volume_choice.SetSelection(0)
        self.volume = volumes[0]
        self.open_folder(ROOT)

    def on_volume(self, event):
        self.volume = self.volumes[self.volume_choice.GetSelection()]
        self.open_folder(ROOT)

    def open_folder(self, folder):
        folder = posixpath.normpath(posixpath.join(ROOT, folder))
        volume = self.volume

        async def read(client):
            return await list_directory(client, volume, folder)

        def show(items):
            self.folder = folder
            self.searching = False
            self.address.SetValue(folder)
            self.show_items(items, full_paths=False)
            self.status.SetLabel(volume.describe())
        self.run(_("Reading {folder}...").format(folder=folder), read, show)

    def on_search(self, event):
        pattern = self.search.GetValue().strip()
        if not pattern:
            return
        volume, folder = self.volume, self.folder

        async def search(client):
            return await find_files(client, volume, pattern, folder)

        def show(items):
            self.searching = True
            self.show_items(items, full_paths=True)
            self.status.SetLabel(_("{count} found for \"{pattern}\" in {folder}").format(count=len(items), pattern=pattern, folder=folder))
        self.run(_("Searching {folder}...").format(folder=folder), search, show)

    def show_items(self, items, full_paths):
        self.items = items
        self.list.DeleteAllItems()
        for index, item in enumerate(items):
            name = item.path if full_paths else item.name
            self.list.InsertItem(index, name, IMAGE_FOLDER if item.is_directory else IMAGE_FILE)
            self.list.SetItem(index, COLUMN_SIZE, "" if item.is_directory else f"{item.size:,}")
            self.list.SetItem(index, COLUMN_MODIFIED, item.modified.strftime("%Y-%m-%d %H:%M") if item.modified else "")

    def selected_items(self):
        indexes = []
        index = self.list.GetFirstSelected()
        while index != -1:
            indexes.append(index)
            index = self.list.GetNextSelected(index)
        return [self.items[index] for index in indexes if index < len(self.items)]

    def on_activated(self, event):
        item = self.items[event.GetIndex()]
        if item.is_directory:
            self.open_folder(item.path)
        else:
            self.on_copy_off(None)

    def on_copy_off(self, event):
        files = [item for item in self.selected_items() if not item.is_directory]
        if not files:
            return
        with wx.DirDialog(self, _("Copy to which folder?")) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            destination = Path(dialog.GetPath())
        volume = self.volume

        async def copy(client):
            for item in files:
                (destination / item.name).write_bytes(await read_file(client, volume, item.path))
            return len(files)
        self.run(_("Copying from the card..."), copy, lambda count: self.status.SetLabel(
            _("Copied {count} files to {folder}").format(count=count, folder=destination)))

    def choose_files(self, title, wildcard="*.*"):
        with wx.FileDialog(self, title, wildcard=wildcard, style=wx.FD_OPEN | wx.FD_MULTIPLE | wx.FD_FILE_MUST_EXIST) as dialog:
            return dialog.GetPaths() if dialog.ShowModal() == wx.ID_OK else []

    def on_copy_on(self, event):
        self.copy_to_card(self.choose_files(_("Copy to Card")))

    def copy_to_card(self, paths):
        if not paths or not self.connected or self.busy:
            return
        volume, folder = self.volume, self.folder

        async def copy(client):
            for path in paths:
                path = Path(path)
                await write_file(client, volume, posixpath.join(folder, path.name), path.read_bytes())
        self.run(_("Copying to the card..."), copy, lambda result: self.open_folder(folder))

    def on_install(self, event):
        paths = self.choose_files(_("Install to Card"), _("Palm applications and databases (*.prc;*.pdb;*.pqa)|*.prc;*.pdb;*.pqa"))
        if not paths:
            return
        volume = self.volume

        async def install(client):
            return await install_to_card(client, volume, paths)

        def installed(card_paths):
            self.open_folder(posixpath.dirname(card_paths[0]))
        self.run(_("Installing to the card..."), install, installed)

    def on_new_folder(self, event):
        with wx.TextEntryDialog(self, _("Folder name:"), _("New Folder")) as dialog:
            if dialog.ShowModal() != wx.ID_OK or not dialog.GetValue().strip():
                return
            path = posixpath.join(self.folder, dialog.GetValue().strip())
        volume, folder = self.volume, self.folder

        async def create(client):
            await client.create_directory(volume.ref, path)
        self.run(_("Creating {path}...").format(path=path), create, lambda result: self.open_folder(folder))

    def on_delete(self, event):
        items = self.selected_items()
        if not items:
            return
        names = "\n".join(item.path for item in items)
        if wx.MessageBox(_("Delete these from the card?\n\n{names}").format(names=names), _("Delete"),
                         wx.YES_NO | wx.ICON_WARNING, self) != wx.YES:
            return
        volume, folder = self.volume, self.folder

        async def delete(client):
            for item in items:
                await client.delete_file(volume.ref, item.path)
        self.run(_("Deleting..."), delete, lambda result: self.open_folder(folder))

    def on_close(self, event):
        self.service.close_card_session()
        self.manager.card_browser = None
        self.Destroy()
