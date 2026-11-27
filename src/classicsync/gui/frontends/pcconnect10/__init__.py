from pathlib import Path

import wx

from .... import __version__
from ....i18n import N_, _
from ....install import InstallError, install_file
from ....pcconnect.nand import dump_nand
from ...branding import about_headline, casio_disclaimer, rebrand, title
from ...common.artwork import Artwork, draw_sync_badge, drawn_icon
from ...common.layout import dialog_size, place
from ...service import STATE_CONNECTED
from ..activesync31.explore import ExploreWindow
from ..base import Frontend
from .dialogs import BackupDialog, ConnectionSettingsDialog, OptionsDialog, ProgressDialog, PropertiesDialog

FRONTEND_KEY = "pcconnect10"
TITLE = title(FRONTEND_KEY)
PRODUCT = "pc-connect-1.01"
MAIN_MODULE = "PCconnect.exe"
STARTER_MODULE = "PCLSTART.exe"
TOOLBAR_SIZE = 48
TOOLBAR_COUNT = 3
BACKUP_NAME = "BE-300 backup.bin"
SYNCHRONIZE_UNAVAILABLE = N_("ClassicSync cannot synchronize CASSIOPEIA data yet: the Casio record formats for Addresses, Schedule "
                             "and To Do are still being worked out.\n\nTo copy files, use Tools > Explore. To install "
                             "programs, use Tools > Install Application.")
RESTORE_UNAVAILABLE = N_("ClassicSync cannot restore the CASSIOPEIA yet. Restoring rewrites the whole flash memory in Safe Mode, "
                         "which needs more testing before it is safe to offer.\n\nBackups made here are kept as complete images "
                         "for when restore is available.")

ORIGINAL_ID_OFFSET = 30000
ID_PROPERTIES = 32776 - ORIGINAL_ID_OFFSET
ID_SYNCHRONIZE = 32771 - ORIGINAL_ID_OFFSET
ID_BACKUP = 32773 - ORIGINAL_ID_OFFSET
ID_RESTORE = 32774 - ORIGINAL_ID_OFFSET
ID_DATA_SYNC_SETTINGS = 32777 - ORIGINAL_ID_OFFSET
ID_FOLDER_SYNC_SETTINGS = 32778 - ORIGINAL_ID_OFFSET
ID_CONNECTION_SETTINGS = 32779 - ORIGINAL_ID_OFFSET
ID_OPTIONS = 32780 - ORIGINAL_ID_OFFSET
ID_EXPLORE = 2001
ID_INSTALL = 2002


class PcConnectArtwork(Artwork):
    def __init__(self):
        super().__init__(PRODUCT)

    def toolbar_bitmaps(self):
        def fallback():
            return [draw_sync_badge(TOOLBAR_SIZE, wx.Colour(30, 60, 200))] * TOOLBAR_COUNT
        return self.cached("toolbar", lambda: self.strip(MAIN_MODULE, "bitmap_128.bmp", TOOLBAR_SIZE, TOOLBAR_COUNT, fallback))

    def application_icons(self):
        return super().application_icons(MAIN_MODULE, 128)

    def icon_bitmap(self, number, size=32):
        return self.icon_as_bitmap(MAIN_MODULE, number, size, lambda: draw_sync_badge(size, wx.Colour(30, 60, 200)))

    def tray_icon(self):
        return self.cached("tray", lambda: self.icon(STARTER_MODULE, 101, 16, lambda: drawn_icon(32, "connected")))


class AboutDialog(wx.Dialog):
    def __init__(self, parent, artwork):
        super().__init__(parent, title=rebrand(_("About PC Connect"), FRONTEND_KEY))
        self.SetClientSize(dialog_size(self, 186, 104))
        wx.StaticBitmap(self, bitmap=artwork.icon_bitmap(128), pos=self.ConvertDialogToPixels(wx.Point(21, 8)))
        place(self, wx.StaticText, 44, 12, 135, 9, about_headline(FRONTEND_KEY, __version__))
        place(self, wx.StaticText, 7, 34, 172, 40, casio_disclaimer())
        place(self, wx.Button, 72, 83, 42, 14, _("OK"), id=wx.ID_OK).SetDefault()
        self.CentreOnParent()


class MainWindow(wx.Frame):
    def __init__(self, frontend):
        super().__init__(None, title=TITLE, size=wx.Size(420, 300))
        self.frontend = frontend
        self.SetIcons(frontend.artwork.application_icons())
        self.SetMenuBar(self.build_menus())
        toolbar = self.CreateToolBar(wx.TB_HORIZONTAL | wx.TB_FLAT | wx.TB_TEXT)
        toolbar.SetToolBitmapSize(wx.Size(TOOLBAR_SIZE, TOOLBAR_SIZE))
        bitmaps = frontend.artwork.toolbar_bitmaps()
        for identifier, label, bitmap in zip((ID_SYNCHRONIZE, ID_BACKUP, ID_RESTORE), (_("Synchronize"), _("Backup"), _("Restore")), bitmaps):
            toolbar.AddTool(identifier, label, bitmap, label)
        toolbar.Realize()
        self.listing = wx.ListCtrl(self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        self.listing.InsertColumn(0, _("Item"), width=150)
        self.listing.InsertColumn(1, _("Status"), width=240)
        self.CreateStatusBar()
        self.Bind(wx.EVT_MENU, self.on_command)
        self.Bind(wx.EVT_CLOSE, self.on_close)
        self.update_state(frontend.service.state, frontend.service.announcement)

    def build_menus(self):
        menus = wx.MenuBar()
        file_menu = wx.Menu()
        file_menu.Append(ID_PROPERTIES, _("P&roperties..."))
        file_menu.AppendSeparator()
        file_menu.Append(wx.ID_EXIT, _("E&xit"))
        menus.Append(file_menu, _("&File"))
        tools = wx.Menu()
        tools.Append(ID_SYNCHRONIZE, _("&Synchronize"))
        tools.Append(ID_BACKUP, _("&Backup..."))
        tools.Append(ID_RESTORE, _("&Restore..."))
        tools.AppendSeparator()
        tools.Append(ID_EXPLORE, _("&Explore..."))
        tools.Append(ID_INSTALL, _("&Install Application..."))
        menus.Append(tools, _("&Tools"))
        settings = wx.Menu()
        settings.Append(ID_DATA_SYNC_SETTINGS, _("&Data Synchronization Settings..."))
        settings.Append(ID_FOLDER_SYNC_SETTINGS, _("&Folder Synchronization Settings..."))
        settings.Append(ID_CONNECTION_SETTINGS, _("&Connection Settings..."))
        settings.Append(ID_OPTIONS, _("&Options..."))
        menus.Append(settings, _("&Settings"))
        help_menu = wx.Menu()
        help_menu.Append(wx.ID_ABOUT, _("&About PC Connect..."))
        menus.Append(help_menu, _("&Help"))
        return menus

    def update_state(self, state, announcement):
        connected = state == STATE_CONNECTED
        for identifier in (ID_SYNCHRONIZE, ID_BACKUP, ID_RESTORE, ID_EXPLORE, ID_INSTALL, ID_PROPERTIES):
            self.GetMenuBar().Enable(identifier, connected)
            if self.GetToolBar().FindById(identifier):
                self.GetToolBar().EnableTool(identifier, connected)
        self.listing.DeleteAllItems()
        if connected and announcement is not None:
            rows = list(self.frontend.device_properties(announcement))
        else:
            rows = [(_("Connection"), _("Waiting for CASSIOPEIA"))]
        for label, value in rows:
            index = self.listing.InsertItem(self.listing.GetItemCount(), label)
            self.listing.SetItem(index, 1, str(value))
        self.SetStatusText(_("Ready") if connected else _("Waiting for connection"))

    def on_command(self, event):
        identifier = event.GetId()
        frontend = self.frontend
        if identifier == wx.ID_EXIT:
            frontend.quit()
        elif identifier == ID_PROPERTIES:
            with PropertiesDialog(self, frontend.device_properties(frontend.service.announcement)) as dialog:
                dialog.ShowModal()
        elif identifier == ID_BACKUP:
            frontend.back_up(self)
        elif identifier in (ID_SYNCHRONIZE, ID_DATA_SYNC_SETTINGS, ID_FOLDER_SYNC_SETTINGS):
            wx.MessageBox(_(SYNCHRONIZE_UNAVAILABLE), TITLE, wx.OK | wx.ICON_INFORMATION, self)
        elif identifier == ID_RESTORE:
            wx.MessageBox(_(RESTORE_UNAVAILABLE), TITLE, wx.OK | wx.ICON_INFORMATION, self)
        elif identifier == ID_EXPLORE:
            frontend.show_explore()
        elif identifier == ID_INSTALL:
            frontend.install(self)
        elif identifier == ID_CONNECTION_SETTINGS:
            frontend.show_connection_settings(self)
        elif identifier == ID_OPTIONS:
            frontend.show_options(self)
        elif identifier == wx.ID_ABOUT:
            with AboutDialog(self, frontend.artwork) as dialog:
                dialog.ShowModal()
        else:
            event.Skip()

    def on_close(self, event):
        self.frontend.main_window = None
        self.Destroy()


class PcConnectFrontend(Frontend):
    key = FRONTEND_KEY
    title = TITLE

    def __init__(self, application):
        super().__init__(application)
        self.artwork = PcConnectArtwork()
        self.main_window = None
        self.explore_window = None

    def start(self, initial=False):
        if initial or self.service.state == STATE_CONNECTED:
            self.show_main_window()

    def stop(self):
        super().stop()
        for window in (self.explore_window, self.main_window):
            if window:
                try:
                    window.Destroy()
                except RuntimeError:
                    pass
        self.explore_window = None
        self.main_window = None

    def on_state(self, state, announcement, error):
        if state == STATE_CONNECTED and self.settings.open_on_connect:
            self.show_main_window()
        if self.main_window:
            self.main_window.update_state(state, announcement)
        if self.explore_window and state != STATE_CONNECTED:
            try:
                self.explore_window.Destroy()
            except RuntimeError:
                pass
            self.explore_window = None

    def on_details(self, announcement):
        if self.main_window:
            self.main_window.update_state(self.service.state, announcement)

    def show_main_window(self):
        if self.main_window is None:
            self.main_window = MainWindow(self)
        self.main_window.Show()
        self.main_window.Raise()

    def show_explore(self):
        if self.service.state != STATE_CONNECTED:
            return
        if self.explore_window:
            try:
                self.explore_window.Raise()
                return
            except RuntimeError:
                self.explore_window = None
        self.explore_window = ExploreWindow(self)
        self.explore_window.Show()

    def show_connection_settings(self, parent):
        with ConnectionSettingsDialog(parent, self.settings) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            changed = dialog.port != self.settings.pcconnect_port
            self.settings.pcconnect_port = dialog.port
            self.settings.save()
        if changed:
            self.application.apply_settings(True)

    def show_options(self, parent):
        with OptionsDialog(parent, self.settings) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            self.settings.sync_mode = "connect" if dialog.on_connect.GetValue() else "manual"
            self.settings.sync_clock_on_connect = dialog.time.GetValue()
            self.settings.save()

    def back_up(self, parent):
        default = Path.home() / BACKUP_NAME
        with BackupDialog(parent, self.artwork.icon_bitmap(135), default) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            path = dialog.path.GetValue().strip()
        session = self.service.desktop
        wil = getattr(session, "wil", None)
        if not path or wil is None:
            return
        progress = ProgressDialog(parent, _("Backing up the CASSIOPEIA to {path}").format(path=path))
        progress.Show()

        def report(done, total):
            wx.CallAfter(lambda: progress and progress.update(done, total))

        def finished(future):
            def show():
                progress.Destroy()
                error = future.exception()
                if error:
                    wx.MessageBox(_("The backup failed: {error}").format(error=error), TITLE, wx.OK | wx.ICON_ERROR, parent)
                elif future.result() is None:
                    Path(path).unlink(missing_ok=True)
                else:
                    wx.MessageBox(_("The backup is complete."), TITLE, wx.OK | wx.ICON_INFORMATION, parent)
            wx.CallAfter(show)

        future = self.service.submit(dump_nand(wil, path, report, lambda: progress.cancelled))
        future.add_done_callback(finished)

    def install(self, parent):
        with wx.FileDialog(parent, _("Install Application"), wildcard=_("CASSIOPEIA applications (*.cbea)|*.cbea"),
                           style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            path = dialog.GetPath()

        def installed(result, error):
            if error:
                text = str(error) if isinstance(error, InstallError) else _("The installation failed: {error}").format(error=error)
                wx.MessageBox(text, TITLE, wx.OK | wx.ICON_ERROR, parent)
            else:
                wx.MessageBox(_("{name} was sent to the CASSIOPEIA, which finishes the installation.").format(name=Path(path).name),
                              TITLE, wx.OK | wx.ICON_INFORMATION, parent)
        self.application.run_on_device(lambda client: install_file(client, path), installed)
