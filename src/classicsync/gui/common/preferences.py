import wx

from ...i18n import _, available_languages
from ..branding import disclaimer, NAMING_AUTHENTIC, NAMING_CLASSICSYNC, PRODUCT_NAME, palm_disclaimer, set_naming
from ..frontends import AUTOMATIC, FRONTENDS, frontend_label
from ..settings import PORT_USES, USE_PALM, USE_WINDOWS_CE, port_entry
from .layout import dialog_size, place

PAGE_GENERAL = "general"
PAGE_WINDOWS_CE = "windows-ce"
PAGE_PALM = "palm"
PAGE_PORTS = "ports"
PAGE_ORDER = [PAGE_GENERAL, PAGE_WINDOWS_CE, PAGE_PALM, PAGE_PORTS]
PORT_SPEEDS = [0, 115200, 57600, 38400, 28800, 19200, 14400, 9600]
COLUMN_PORT, COLUMN_USE, COLUMN_SPEED = range(3)


def use_label(use):
    return _("Palm") if use == USE_PALM else _("Windows CE")


def speed_label(baud):
    return str(baud) if baud else _("Automatic")


def language_label(code):
    info = wx.Locale.FindLanguageInfo(code)
    return f"{info.Description} ({code})" if info else code


class GeneralPage(wx.Panel):
    def __init__(self, parent, settings):
        super().__init__(parent)
        place(self, wx.StaticText, 8, 10, 62, 9, _("&Naming:"))
        self.namings = [NAMING_CLASSICSYNC, NAMING_AUTHENTIC]
        self.naming = place(self, wx.Choice, 72, 8, 150, 12, choices=[PRODUCT_NAME, _("Authentic (original product names)")])
        self.naming.SetSelection(self.namings.index(settings.naming) if settings.naming in self.namings else 0)
        place(self, wx.StaticText, 8, 28, 62, 9, _("&Language:"))
        self.languages = [""] + available_languages()
        self.language = place(self, wx.Choice, 72, 26, 150, 12,
                              choices=[_("System default")] + [language_label(code) for code in self.languages[1:]])
        self.language.SetSelection(self.languages.index(settings.language) if settings.language in self.languages else 0)
        place(self, wx.StaticLine, 8, 48, 214, 1)
        place(self, wx.StaticText, 8, 54, 214, 36, disclaimer())
        place(self, wx.StaticText, 8, 92, 214, 27, palm_disclaimer())


class WindowsCePage(wx.Panel):
    def __init__(self, parent, application):
        super().__init__(parent)
        settings = application.settings
        place(self, wx.StaticText, 8, 8, 214, 18,
              _("Choose which desktop software to recreate. Automatic matches the software to the device's version of Windows CE."))
        place(self, wx.StaticText, 8, 34, 62, 9, _("&Desktop software:"))
        self.keys = [AUTOMATIC] + [key for key in FRONTENDS if key in application.frontend_classes]
        self.frontend = place(self, wx.Choice, 72, 32, 150, 12, choices=[frontend_label(key) for key in self.keys])
        self.frontend.SetSelection(self.keys.index(settings.frontend) if settings.frontend in self.keys else 0)
        place(self, wx.StaticText, 8, 54, 62, 9, _("&Local RAPI address:"))
        self.proxy = place(self, wx.TextCtrl, 72, 52, 90, 12, settings.rapi_proxy)
        place(self, wx.StaticText, 72, 67, 150, 18, _("Command-line tools reach the connected device here."))
        place(self, wx.StaticText, 8, 88, 62, 9, _("D&evice RAPI:"))
        self.device_rapi = place(self, wx.TextCtrl, 72, 86, 150, 12, settings.network_device_rapi)
        place(self, wx.StaticText, 72, 101, 150, 27, _("For network devices reached through a tunnel: HOST:PORT, or NAME=HOST:PORT for each device. Leave empty to use the device's own address."))


class PalmPage(wx.Panel):
    def __init__(self, parent, settings):
        super().__init__(parent)
        place(self, wx.StaticText, 8, 8, 214, 18,
              _("Synchronize Palm OS handhelds with HotSync. Press the HotSync button on the cradle to start."))
        self.usb = place(self, wx.CheckBox, 8, 32, 214, 10, _("Allow HotSync over &USB"))
        self.usb.SetValue(settings.palm_usb_enabled)
        self.tray = place(self, wx.CheckBox, 8, 48, 214, 10, _("Show the HotSync Manager &icon in the taskbar"))
        self.tray.SetValue(settings.show_hotsync_tray)
        place(self, wx.StaticText, 8, 66, 214, 18, _("For a serial cradle or cable, add its port on the Serial Ports page and use it for Palm."))


class PortsPage(wx.Panel):
    def __init__(self, parent, settings):
        super().__init__(parent)
        from ..frontends.activesync31.connection_settings import available_ports
        self.entries = [dict(entry) for entry in settings.serial_ports if entry["port"]]
        place(self, wx.StaticText, 8, 6, 214, 9, _("Listen for devices on the ticked ports."))
        self.list = place(self, wx.ListCtrl, 8, 17, 214, 64, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        self.list.EnableCheckBoxes()
        self.list.AppendColumn(_("Port"), width=self.ConvertDialogToPixels(wx.Size(110, 0)).width)
        self.list.AppendColumn(_("Use for"), width=self.ConvertDialogToPixels(wx.Size(52, 0)).width)
        self.list.AppendColumn(_("Speed"), width=self.ConvertDialogToPixels(wx.Size(44, 0)).width)
        place(self, wx.StaticText, 8, 89, 30, 9, _("&Port:"))
        self.ports = [device for device, _description in available_ports()]
        self.port = place(self, wx.ComboBox, 38, 87, 96, 92, choices=self.ports, style=wx.CB_DROPDOWN)
        place(self, wx.StaticText, 138, 89, 26, 9, _("S&peed:"))
        self.speed = place(self, wx.Choice, 164, 87, 58, 92, choices=[speed_label(baud) for baud in PORT_SPEEDS])
        place(self, wx.StaticText, 8, 105, 30, 9, _("&Use for:"))
        self.use = place(self, wx.Choice, 38, 103, 96, 92, choices=[use_label(use) for use in PORT_USES])
        self.add = place(self, wx.Button, 138, 102, 41, 14, _("&Add"))
        self.remove = place(self, wx.Button, 181, 102, 41, 14, _("&Remove"))
        for entry in self.entries:
            self._append_row(entry)
        self.list.Bind(wx.EVT_LIST_ITEM_SELECTED, self.on_select)
        self.list.Bind(wx.EVT_LIST_ITEM_CHECKED, self.on_check)
        self.list.Bind(wx.EVT_LIST_ITEM_UNCHECKED, self.on_check)
        self.port.Bind(wx.EVT_TEXT, self.on_edit)
        self.speed.Bind(wx.EVT_CHOICE, self.on_edit)
        self.use.Bind(wx.EVT_CHOICE, self.on_edit)
        self.add.Bind(wx.EVT_BUTTON, self.on_add)
        self.remove.Bind(wx.EVT_BUTTON, self.on_remove)
        if self.entries:
            self.list.Select(0)
        self._update_editors()

    def _append_row(self, entry):
        row = self.list.InsertItem(self.list.GetItemCount(), entry["port"])
        self._show_row(row, entry)

    def _show_row(self, row, entry):
        self.list.SetItem(row, COLUMN_PORT, entry["port"])
        self.list.SetItem(row, COLUMN_USE, use_label(entry["use"]))
        self.list.SetItem(row, COLUMN_SPEED, speed_label(entry["baud"]))
        self.list.CheckItem(row, entry["enabled"])

    def selected(self):
        return self.list.GetFirstSelected()

    def _update_editors(self):
        row = self.selected()
        for control in (self.port, self.speed, self.use, self.remove):
            control.Enable(row >= 0)
        if row < 0:
            return
        entry = self.entries[row]
        self.port.ChangeValue(entry["port"])
        self.speed.SetSelection(PORT_SPEEDS.index(entry["baud"]) if entry["baud"] in PORT_SPEEDS else 0)
        self.use.SetSelection(PORT_USES.index(entry["use"]))

    def on_select(self, event):
        self._update_editors()

    def on_check(self, event):
        self.entries[event.GetIndex()]["enabled"] = self.list.IsItemChecked(event.GetIndex())

    def on_edit(self, event):
        row = self.selected()
        if row < 0:
            return
        entry = self.entries[row]
        entry["port"] = self.port.GetValue().strip()
        entry["baud"] = PORT_SPEEDS[max(self.speed.GetSelection(), 0)]
        entry["use"] = PORT_USES[max(self.use.GetSelection(), 0)]
        self._show_row(row, entry)

    def on_add(self, event):
        used = {entry["port"] for entry in self.entries}
        port = next((device for device in self.ports if device not in used), "")
        entry = port_entry(port, use=USE_WINDOWS_CE)
        self.entries.append(entry)
        self._append_row(entry)
        self.list.Select(len(self.entries) - 1)
        self._update_editors()
        self.port.SetFocus()

    def on_remove(self, event):
        row = self.selected()
        if row < 0:
            return
        del self.entries[row]
        self.list.DeleteItem(row)
        if self.entries:
            self.list.Select(min(row, len(self.entries) - 1))
        self._update_editors()

    def chosen_entries(self):
        chosen = []
        for entry in self.entries:
            if entry["port"] and entry["port"] not in {other["port"] for other in chosen}:
                chosen.append(entry)
        return chosen


class PreferencesDialog(wx.Dialog):
    def __init__(self, parent, application, page=PAGE_GENERAL):
        super().__init__(parent, title=_("{product} Settings").format(product=PRODUCT_NAME))
        self.application = application
        settings = application.settings
        self.SetClientSize(dialog_size(self, 250, 180))
        self.notebook = wx.Notebook(self, pos=self.ConvertDialogToPixels(wx.Point(5, 5)), size=dialog_size(self, 240, 150))
        self.general = GeneralPage(self.notebook, settings)
        self.windows_ce = WindowsCePage(self.notebook, application)
        self.palm = PalmPage(self.notebook, settings)
        self.ports = PortsPage(self.notebook, settings)
        self.notebook.AddPage(self.general, _("General"))
        self.notebook.AddPage(self.windows_ce, _("Windows CE"))
        self.notebook.AddPage(self.palm, _("Palm"))
        self.notebook.AddPage(self.ports, _("Serial Ports"))
        self.notebook.SetSelection(PAGE_ORDER.index(page) if page in PAGE_ORDER else 0)
        place(self, wx.Button, 138, 160, 50, 14, _("OK"), id=wx.ID_OK).SetDefault()
        place(self, wx.Button, 192, 160, 50, 14, _("Cancel"), id=wx.ID_CANCEL)
        self.Bind(wx.EVT_BUTTON, self.on_ok, id=wx.ID_OK)
        self.CentreOnScreen()

    def on_ok(self, event):
        settings = self.application.settings
        general, windows_ce, palm = self.general, self.windows_ce, self.palm
        device_rapi = windows_ce.device_rapi.GetValue().strip()
        serial_ports = self.ports.chosen_entries()
        ports_changed = serial_ports != settings.serial_ports
        connection_changed = (settings.rapi_proxy != windows_ce.proxy.GetValue().strip() or settings.network_device_rapi != device_rapi
                              or ports_changed)
        palm_changed = settings.palm_usb_enabled != palm.usb.GetValue() or settings.show_hotsync_tray != palm.tray.GetValue() or ports_changed
        language = general.languages[general.language.GetSelection()]
        naming = general.namings[general.naming.GetSelection()]
        presentation_changed = language != settings.language or naming != settings.naming
        settings.frontend = windows_ce.keys[windows_ce.frontend.GetSelection()]
        settings.naming = naming
        settings.language = language
        settings.rapi_proxy = windows_ce.proxy.GetValue().strip()
        settings.network_device_rapi = device_rapi
        settings.palm_usb_enabled = palm.usb.GetValue()
        settings.show_hotsync_tray = palm.tray.GetValue()
        settings.serial_ports = serial_ports
        settings.save()
        set_naming(naming)
        self.EndModal(wx.ID_OK)
        if presentation_changed:
            wx.MessageBox(_("Naming and language changes take effect the next time {product} starts.").format(product=PRODUCT_NAME),
                          PRODUCT_NAME, wx.OK | wx.ICON_INFORMATION)
        self.application.apply_settings(connection_changed)
        if palm_changed:
            self.application.apply_palm_settings()


def show_preferences(parent, application, page=PAGE_GENERAL):
    with PreferencesDialog(parent, application, page) as dialog:
        dialog.ShowModal()
