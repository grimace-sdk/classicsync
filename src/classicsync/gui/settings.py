import json
from dataclasses import asdict, dataclass, field

from ..paths import data_directory

USE_WINDOWS_CE = "windows-ce"
USE_PALM = "palm"
PORT_USES = (USE_WINDOWS_CE, USE_PALM)


def port_entry(port, enabled=True, use=USE_WINDOWS_CE, baud=0):
    return {"port": port, "enabled": enabled, "use": use, "baud": baud}


def migrate(stored):
    if "serial_ports" not in stored and stored.get("serial_port"):
        stored["serial_ports"] = [port_entry(stored["serial_port"], stored.get("serial_enabled", True), USE_WINDOWS_CE,
                                             stored.get("serial_baud", 0))]
    return stored


@dataclass
class Settings:
    serial_ports: list = field(default_factory=list)
    usb_enabled: bool = True
    last_baud: int = 0
    network_enabled: bool = False
    network_device_rapi: str = ""
    show_tray_icon: bool = True
    open_on_connect: bool = True
    sync_clock_on_connect: bool = False
    sync_mode: str = "manual"
    show_details: bool = True
    toolbar_style: str = "large"
    rapi_proxy: str = "127.0.0.1:9990"
    frontend: str = "auto"
    language: str = ""
    naming: str = "classicsync"
    convert_files: bool = True
    device_to_desktop: dict = field(default_factory=dict)
    desktop_to_device: dict = field(default_factory=dict)
    last_frontend: str = ""
    last_upload_folder: str = ""
    last_download_folder: str = ""
    window_rect: list = field(default_factory=list)
    saved_passwords: dict = field(default_factory=dict)
    palm_pc_id: int = 0
    palm_usb_enabled: bool = True
    show_hotsync_tray: bool = True
    pcconnect_enabled: bool = True
    pcconnect_port: str = ""

    @classmethod
    def path(cls):
        return data_directory() / "settings.json"

    @classmethod
    def load(cls):
        try:
            stored = json.loads(cls.path().read_text())
        except (OSError, ValueError):
            return cls()
        known = {name: value for name, value in migrate(stored).items() if name in cls.__dataclass_fields__}
        return cls(**known)

    def listening_ports(self, use):
        return [entry for entry in self.serial_ports if entry["enabled"] and entry["use"] == use and entry["port"]]

    def _primary_port(self, create=False):
        for entry in self.serial_ports:
            if entry["use"] == USE_WINDOWS_CE:
                return entry
        if not create:
            return None
        entry = port_entry("")
        self.serial_ports.append(entry)
        return entry

    @property
    def serial_port(self):
        entry = self._primary_port()
        return entry["port"] if entry else ""

    @serial_port.setter
    def serial_port(self, port):
        entry = self._primary_port(create=True)
        self.serial_ports = [other for other in self.serial_ports if other is entry or not port or other["port"] != port]
        entry["port"] = port

    @property
    def serial_enabled(self):
        entry = self._primary_port()
        return bool(entry and entry["enabled"])

    @serial_enabled.setter
    def serial_enabled(self, enabled):
        self._primary_port(create=True)["enabled"] = enabled

    @property
    def serial_baud(self):
        entry = self._primary_port()
        return entry["baud"] if entry else 0

    @serial_baud.setter
    def serial_baud(self, baud):
        self._primary_port(create=True)["baud"] = baud

    def save(self):
        self.serial_ports = [entry for entry in self.serial_ports if entry["port"]]
        path = self.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2))
