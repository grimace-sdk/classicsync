from pathlib import Path

import wx

from ....i18n import _
from ..activesync31.connection_settings import available_ports
from ...common.layout import dialog_size, place

AUTO_DETECT = ""
USB_PORT = "usb"
OTHER_PREFIXES = ("tcp:",)


class ConnectionSettingsDialog(wx.Dialog):
    def __init__(self, parent, settings):
        super().__init__(parent, title=_("Connection Settings"))
        self.settings = settings
        self.SetClientSize(dialog_size(self, 262, 129))
        place(self, wx.StaticBox, 7, 10, 248, 80, _("Choose a communication port"))
        self.auto = place(self, wx.RadioButton, 16, 24, 87, 10, _("Auto Detect"), style=wx.RB_GROUP)
        self.serial = place(self, wx.RadioButton, 16, 38, 50, 10, _("Serial Port:"))
        self.usb = place(self, wx.RadioButton, 16, 51, 31, 10, _("USB"))
        self.other = place(self, wx.RadioButton, 16, 65, 55, 10, _("Other Port:"))
        ports = [device for device, _description in available_ports() if not device.startswith("usb")]
        self.ports = place(self, wx.Choice, 73, 36, 100, 69, choices=ports)
        self.other_port = place(self, wx.TextCtrl, 73, 63, 102, 14, "")
        self.other_port.SetToolTip(_("tcp:HOST:PORT for an emulator"))
        place(self, wx.Button, 166, 108, 42, 14, _("OK"), id=wx.ID_OK).SetDefault()
        place(self, wx.Button, 213, 108, 42, 14, _("Cancel"), id=wx.ID_CANCEL)
        current = settings.pcconnect_port
        if current == USB_PORT:
            self.usb.SetValue(True)
        elif current.startswith(OTHER_PREFIXES):
            self.other.SetValue(True)
            self.other_port.SetValue(current)
        elif current:
            self.serial.SetValue(True)
            if current not in ports:
                self.ports.Append(current)
            self.ports.SetStringSelection(current)
        else:
            self.auto.SetValue(True)
        if self.ports.GetSelection() == wx.NOT_FOUND and self.ports.GetCount():
            self.ports.SetSelection(0)
        self.Bind(wx.EVT_BUTTON, self.on_ok, id=wx.ID_OK)
        self.CentreOnParent()

    def chosen_port(self):
        if self.serial.GetValue():
            return self.ports.GetStringSelection()
        if self.usb.GetValue():
            return USB_PORT
        if self.other.GetValue():
            return self.other_port.GetValue().strip()
        return AUTO_DETECT

    def on_ok(self, event):
        self.port = self.chosen_port()
        self.EndModal(wx.ID_OK)


class OptionsDialog(wx.Dialog):
    def __init__(self, parent, settings):
        super().__init__(parent, title=_("Options"))
        self.SetClientSize(dialog_size(self, 262, 128))
        place(self, wx.StaticBox, 6, 7, 249, 40, _("Synchronization Mode"))
        self.on_connect = place(self, wx.RadioButton, 12, 18, 184, 10, _("Synchronize when connection established."), style=wx.RB_GROUP)
        self.manual = place(self, wx.RadioButton, 12, 32, 161, 10, _("Synchronize manually."))
        (self.on_connect if settings.sync_mode == "connect" else self.manual).SetValue(True)
        place(self, wx.StaticBox, 6, 61, 249, 32, _("Time Synchronization"))
        self.time = place(self, wx.CheckBox, 12, 74, 196, 12, _("Synchronize times when synchronizing application data."))
        self.time.SetValue(settings.sync_clock_on_connect)
        place(self, wx.Button, 163, 107, 42, 14, _("OK"), id=wx.ID_OK).SetDefault()
        place(self, wx.Button, 213, 107, 42, 14, _("Cancel"), id=wx.ID_CANCEL)
        self.CentreOnParent()


class BackupDialog(wx.Dialog):
    def __init__(self, parent, icon, default_path):
        super().__init__(parent, title=_("Backup"))
        self.SetClientSize(dialog_size(self, 276, 193))
        wx.StaticBitmap(self, bitmap=icon, pos=self.ConvertDialogToPixels(wx.Point(7, 10)))
        place(self, wx.StaticText, 35, 10, 234, 30,
              _("Performing the backup operation creates a backup file on this PC that contains everything in the CASSIOPEIA's "
                "flash memory, saved as a complete image."))
        place(self, wx.StaticLine, 7, 47, 262, 1)
        place(self, wx.StaticText, 14, 65, 84, 8, _("Backup File Location:"))
        self.path = place(self, wx.TextCtrl, 16, 77, 202, 14, str(default_path))
        browse = place(self, wx.Button, 221, 77, 42, 14, _("&Browse..."))
        place(self, wx.StaticLine, 7, 113, 262, 1)
        place(self, wx.StaticText, 14, 122, 250, 40,
              _("NOTE:\nThe backup is a raw image of the whole flash memory, about 16 MB. It takes about a minute. PC Connect's own "
                "backup file format is not written yet, so PC Connect cannot restore this file."))
        backup = place(self, wx.Button, 106, 172, 92, 14, _("&Back up"), id=wx.ID_OK)
        place(self, wx.Button, 205, 172, 42, 14, _("Cancel"), id=wx.ID_CANCEL).SetDefault()
        backup.Bind(wx.EVT_BUTTON, lambda event: self.EndModal(wx.ID_OK))
        browse.Bind(wx.EVT_BUTTON, self.on_browse)
        self.CentreOnParent()

    def on_browse(self, event):
        current = Path(self.path.GetValue())
        with wx.FileDialog(self, _("Backup File Location"), str(current.parent), current.name, _("Backup files (*.bin)|*.bin"),
                           wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as dialog:
            if dialog.ShowModal() == wx.ID_OK:
                self.path.SetValue(dialog.GetPath())


class ProgressDialog(wx.Dialog):
    def __init__(self, parent, text):
        super().__init__(parent, title=_("Backup"), style=wx.CAPTION)
        self.SetClientSize(dialog_size(self, 235, 103))
        self.text = place(self, wx.StaticText, 4, 33, 226, 30, text)
        self.gauge = place(self, wx.Gauge, 4, 66, 229, 6, range=100)
        self.detail = place(self, wx.StaticText, 4, 88, 165, 8, "")
        self.cancel_button = place(self, wx.Button, 188, 84, 42, 14, _("Cancel"), id=wx.ID_CANCEL)
        self.cancelled = False
        self.cancel_button.Bind(wx.EVT_BUTTON, self.on_cancel)
        self.CentreOnParent()

    def on_cancel(self, event):
        self.cancelled = True
        self.cancel_button.Disable()

    def update(self, done, total):
        self.gauge.SetValue(done * 100 // max(total, 1))
        self.detail.SetLabel(_("{done} of {total} sectors").format(done=done, total=total))


class PropertiesDialog(wx.Dialog):
    def __init__(self, parent, rows):
        super().__init__(parent, title=_("Properties"))
        self.SetClientSize(dialog_size(self, 251, 193))
        listing = wx.ListCtrl(self, pos=self.ConvertDialogToPixels(wx.Point(7, 7)), size=dialog_size(self, 237, 158),
                              style=wx.LC_REPORT | wx.LC_NO_HEADER | wx.LC_SINGLE_SEL)
        listing.InsertColumn(0, "", width=dialog_size(self, 80, 0).width)
        listing.InsertColumn(1, "", width=dialog_size(self, 150, 0).width)
        for label, value in rows:
            index = listing.InsertItem(listing.GetItemCount(), label)
            listing.SetItem(index, 1, str(value))
        place(self, wx.Button, 202, 172, 42, 14, _("OK"), id=wx.ID_OK).SetDefault()
        self.CentreOnParent()
