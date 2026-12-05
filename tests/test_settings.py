import json

from classicsync.gui.settings import USE_PALM, USE_WINDOWS_CE, Settings, port_entry


def test_single_port_settings_become_a_port_list(tmp_path, monkeypatch):
    monkeypatch.setenv("CLASSICSYNC_HOME", str(tmp_path))
    Settings.path().parent.mkdir(parents=True, exist_ok=True)
    Settings.path().write_text(json.dumps({"serial_port": "/dev/ttyS0", "serial_enabled": False, "serial_baud": 57600}))
    settings = Settings.load()
    assert settings.serial_ports == [port_entry("/dev/ttyS0", False, USE_WINDOWS_CE, 57600)]
    assert (settings.serial_port, settings.serial_enabled, settings.serial_baud) == ("/dev/ttyS0", False, 57600)


def test_windows_ce_dialogs_edit_the_first_windows_ce_port():
    settings = Settings(serial_ports=[port_entry("/dev/ttyS1", use=USE_PALM)])
    assert settings.serial_port == "" and not settings.serial_enabled
    settings.serial_port = "/dev/ttyS0"
    settings.serial_baud = 19200
    assert settings.serial_ports == [port_entry("/dev/ttyS1", use=USE_PALM), port_entry("/dev/ttyS0", baud=19200)]
    assert [entry["port"] for entry in settings.listening_ports(USE_PALM)] == ["/dev/ttyS1"]


def test_choosing_a_palm_port_for_windows_ce_takes_it_over():
    settings = Settings(serial_ports=[port_entry("/dev/ttyS0"), port_entry("/dev/ttyS1", use=USE_PALM)])
    settings.serial_port = "/dev/ttyS1"
    assert settings.serial_ports == [port_entry("/dev/ttyS1")]


def test_saving_drops_ports_without_a_name(tmp_path, monkeypatch):
    monkeypatch.setenv("CLASSICSYNC_HOME", str(tmp_path))
    settings = Settings()
    settings.serial_enabled = True
    settings.save()
    assert Settings.load().serial_ports == []
