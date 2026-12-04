"""Regression tests for issues #474 and #848.

``restore_xkb_layout`` must not call ``setxkbmap`` on Wayland. That tool only
reaches the XWayland X11 server, so re-applying a captured (or default us)
layout leaves XWayland apps on the wrong map while native Wayland apps and
``localectl`` stay correct.

Switching IBus engines must not reach ``setxkbmap`` either: on GNOME Wayland
XWayland's keymap belongs to the compositor, and a rewritten one strands X11
clients on a single group until relogin (#848).
"""

import sys
import unittest
from unittest.mock import MagicMock, patch

# Mock GI so importing ibus_engine does not require a real IBus/GTK stack.
_mock_gi = MagicMock()
_mock_gi_repo = MagicMock()
_mock_gi_repo.IBus = MagicMock()
_mock_gi_repo.GLib = MagicMock()
_mock_gi_repo.GObject = MagicMock()
_mock_gi_repo.IBus.Engine = MagicMock
_mock_gi_repo.GLib.MainLoop = MagicMock
sys.modules["gi"] = _mock_gi
sys.modules["gi.repository"] = _mock_gi_repo

for _key in list(sys.modules.keys()):
    if "vocalinux" in _key and "ibus_engine" in _key:
        del sys.modules[_key]

from vocalinux.text_injection.ibus_engine import restore_xkb_layout  # noqa: E402


def _gnome_reader(sources, options):
    """Fake _read_gnome_input_sources_key returning per-key lists."""

    def _read(key):
        return {"sources": sources, "xkb-options": options}.get(key)

    return _read


class TestRestoreXkbLayoutWayland(unittest.TestCase):
    """restore_xkb_layout must be a no-op on Wayland (issue #474)."""

    @patch("vocalinux.text_injection.ibus_engine.subprocess.run")
    @patch.dict("os.environ", {"XDG_SESSION_TYPE": "wayland"}, clear=True)
    def test_wayland_does_not_call_setxkbmap(self, mock_run):
        self.assertFalse(restore_xkb_layout("de"))
        mock_run.assert_not_called()

    @patch("vocalinux.text_injection.ibus_engine.subprocess.run")
    @patch.dict("os.environ", {"XDG_SESSION_TYPE": "x11"}, clear=True)
    def test_x11_still_restores_layout(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        self.assertTrue(restore_xkb_layout("de"))
        cmds = [c.args[0] for c in mock_run.call_args_list if c.args]
        self.assertTrue(
            any(c[:3] == ["setxkbmap", "-layout", "de"] for c in cmds),
            "X11 should still apply the captured layout",
        )

    @patch("vocalinux.text_injection.ibus_engine.subprocess.run")
    @patch.dict("os.environ", {"XDG_SESSION_TYPE": "x11"}, clear=True)
    def test_empty_layout_is_noop(self, mock_run):
        self.assertFalse(restore_xkb_layout(""))
        mock_run.assert_not_called()


class TestSwitchEngineKeepsXWaylandKeymap(unittest.TestCase):
    """The ``ibus engine NAME`` CLI also runs ``setxkbmap -layout <engine layout>``.

    On GNOME Wayland that replaced XWayland's multi-group keymap with one layout
    after every dictation, so X11 apps could not reach the other input sources.
    """

    @patch("vocalinux.text_injection.ibus_engine.get_current_engine", return_value="hangul")
    @patch("time.sleep")
    @patch("subprocess.run")
    def test_switches_through_the_bus_without_running_a_command(self, mock_run, _sleep, _current):
        with patch("vocalinux.text_injection.ibus_engine.IBus") as mock_ibus:
            mock_ibus.Bus.return_value.set_global_engine.return_value = True
            from vocalinux.text_injection.ibus_engine import switch_engine

            self.assertTrue(switch_engine("hangul"))

        mock_ibus.Bus.return_value.set_global_engine.assert_called_once_with("hangul")
        mock_run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
