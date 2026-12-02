"""Tests for system tray host detection (SNI watcher vs XEmbed tray)."""

import ctypes
from unittest.mock import MagicMock, patch

import pytest

from vocalinux.ui import tray_host
from vocalinux.ui.tray_host import has_xembed_tray, is_wayland_session, tray_host_missing


def _never_called() -> bool:
    raise AssertionError("XEmbed probe must not run here")


class TestTrayHostMissing:
    """The warn/don't-warn decision."""

    @pytest.mark.parametrize(
        "sni, xembed_fallback, wayland, xembed_tray, expected",
        [
            # A StatusNotifierWatcher always hosts the icon.
            (True, True, False, False, False),
            (True, False, True, False, False),
            # X11, GTK 3 AppIndicator: an XEmbed tray is enough.
            (False, True, False, True, False),
            (False, True, False, False, True),
            # GLib AppIndicator has no XEmbed fallback.
            (False, False, False, True, True),
            # Wayland: only the watcher counts (current behaviour).
            (False, True, True, True, True),
        ],
    )
    def test_decision(self, sni, xembed_fallback, wayland, xembed_tray, expected):
        result = tray_host_missing(
            sni,
            xembed_fallback=xembed_fallback,
            wayland=wayland,
            xembed_tray_present=lambda: xembed_tray,
        )
        assert result is expected

    def test_probe_skipped_when_watcher_present(self):
        assert not tray_host_missing(
            True, xembed_fallback=True, wayland=False, xembed_tray_present=_never_called
        )

    def test_probe_skipped_on_wayland(self):
        assert tray_host_missing(
            False, xembed_fallback=True, wayland=True, xembed_tray_present=_never_called
        )

    def test_probe_skipped_without_xembed_fallback(self):
        assert tray_host_missing(
            False, xembed_fallback=False, wayland=False, xembed_tray_present=_never_called
        )


class TestIsWaylandSession:
    @pytest.mark.parametrize(
        "env, expected",
        [
            ({"XDG_SESSION_TYPE": "wayland"}, True),
            ({"XDG_SESSION_TYPE": "Wayland", "DISPLAY": ":0"}, True),
            ({"XDG_SESSION_TYPE": "x11", "WAYLAND_DISPLAY": "wayland-0"}, True),
            ({"WAYLAND_DISPLAY": "wayland-0"}, True),
            ({"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"}, False),
            ({"XDG_SESSION_TYPE": "x11", "WAYLAND_DISPLAY": ""}, False),
            ({"DISPLAY": ":0"}, False),
            ({}, False),
        ],
    )
    def test_detection(self, env, expected):
        assert is_wayland_session(env) is expected

    def test_defaults_to_process_environment(self):
        with patch.dict("os.environ", {"XDG_SESSION_TYPE": "wayland"}, clear=True):
            assert is_wayland_session() is True
        with patch.dict("os.environ", {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"}, clear=True):
            assert is_wayland_session() is False


def _fake_xlib(*, display=0x1234, screen=0, atom=42, owner=0x600001):
    xlib = MagicMock()
    xlib.XOpenDisplay.return_value = display
    xlib.XDefaultScreen.return_value = screen
    xlib.XInternAtom.return_value = atom
    xlib.XGetSelectionOwner.return_value = owner
    return xlib


class TestHasXembedTray:
    def test_no_display_is_false_without_loading_xlib(self):
        with patch.dict("os.environ", {}, clear=True):
            with patch.object(tray_host.ctypes, "CDLL") as cdll:
                assert has_xembed_tray() is False
        cdll.assert_not_called()

    def test_true_when_selection_has_owner(self):
        xlib = _fake_xlib(owner=0x600001)
        with patch.object(tray_host.ctypes, "CDLL", return_value=xlib):
            assert has_xembed_tray(":0") is True

        xlib.XOpenDisplay.assert_called_once_with(b":0")
        xlib.XInternAtom.assert_called_once_with(0x1234, b"_NET_SYSTEM_TRAY_S0", 1)
        xlib.XGetSelectionOwner.assert_called_once_with(0x1234, 42)
        xlib.XCloseDisplay.assert_called_once_with(0x1234)

    def test_false_when_selection_unowned(self):
        xlib = _fake_xlib(owner=0)
        with patch.object(tray_host.ctypes, "CDLL", return_value=xlib):
            assert has_xembed_tray(":0") is False
        xlib.XCloseDisplay.assert_called_once_with(0x1234)

    def test_uses_default_screen_number(self):
        xlib = _fake_xlib(screen=1)
        with patch.object(tray_host.ctypes, "CDLL", return_value=xlib):
            assert has_xembed_tray(":0.1") is True
        xlib.XInternAtom.assert_called_once_with(0x1234, b"_NET_SYSTEM_TRAY_S1", 1)

    def test_false_when_atom_was_never_interned(self):
        xlib = _fake_xlib(atom=0)
        with patch.object(tray_host.ctypes, "CDLL", return_value=xlib):
            assert has_xembed_tray(":0") is False
        xlib.XGetSelectionOwner.assert_not_called()
        xlib.XCloseDisplay.assert_called_once_with(0x1234)

    def test_false_when_display_cannot_open(self):
        xlib = _fake_xlib(display=None)
        with patch.object(tray_host.ctypes, "CDLL", return_value=xlib):
            assert has_xembed_tray(":9") is False
        xlib.XCloseDisplay.assert_not_called()

    def test_false_when_xlib_missing(self):
        with patch.object(tray_host.ctypes, "CDLL", side_effect=OSError("not found")):
            assert has_xembed_tray(":0") is False

    def test_false_and_closes_display_on_xlib_error(self):
        xlib = _fake_xlib()
        xlib.XGetSelectionOwner.side_effect = ctypes.ArgumentError("bad arg")
        with patch.object(tray_host.ctypes, "CDLL", return_value=xlib):
            assert has_xembed_tray(":0") is False
        xlib.XCloseDisplay.assert_called_once_with(0x1234)

    def test_reads_display_from_environment(self):
        xlib = _fake_xlib()
        with patch.dict("os.environ", {"DISPLAY": ":7"}, clear=True):
            with patch.object(tray_host.ctypes, "CDLL", return_value=xlib):
                assert has_xembed_tray() is True
        xlib.XOpenDisplay.assert_called_once_with(b":7")
