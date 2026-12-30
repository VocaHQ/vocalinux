"""Tests for focused-window identity and terminal detection."""

import ctypes.util
import json
import os
import re
import shutil
import subprocess
import threading
import time
import unittest
from typing import Any, Optional
from unittest.mock import MagicMock, mock_open, patch

from fake_x11 import FakeWindow, FakeX11

from vocalinux.text_injection.focused_window import (
    FocusedWindow,
    _process_toolkits,
    environ_uses_ibus_im,
    focused_xwayland_client_without_ibus,
    get_focused_window,
    is_focused_window_terminal,
    looks_like_terminal,
    read_wm_class,
)

_MODULE = "vocalinux.text_injection.focused_window"


class TestLooksLikeTerminal(unittest.TestCase):
    """Unit tests for standalone terminal identity matching."""

    def test_known_terminal_process(self):
        self.assertTrue(looks_like_terminal(FocusedWindow(process_name="kitty")))

    def test_gnome_terminal_app_id(self):
        self.assertTrue(looks_like_terminal(FocusedWindow(app_id="org.gnome.Terminal")))

    def test_ghostty_class(self):
        self.assertTrue(looks_like_terminal(FocusedWindow(wm_class="com.mitchellh.ghostty")))

    def test_xfce_terminal_class(self):
        self.assertTrue(looks_like_terminal(FocusedWindow(wm_class="Xfce4-terminal")))

    def test_st_is_exact_token_only(self):
        self.assertTrue(looks_like_terminal(FocusedWindow(process_name="st")))
        self.assertFalse(looks_like_terminal(FocusedWindow(process_name="steam")))

    def test_editor_is_not_a_terminal(self):
        self.assertFalse(
            looks_like_terminal(
                FocusedWindow(app_id="code", title="terminal.py — Visual Studio Code")
            )
        )

    def test_cursor_nested_terminal_panel_is_not_auto_detected(self):
        self.assertFalse(
            looks_like_terminal(FocusedWindow(app_id="cursor", title="bash — Terminal"))
        )

    def test_browser_is_not_a_terminal(self):
        self.assertFalse(looks_like_terminal(FocusedWindow(app_id="firefox", title="Terminal")))

    def test_empty_window_is_not_a_terminal(self):
        self.assertFalse(looks_like_terminal(FocusedWindow()))

    def test_non_string_identity_is_ignored(self):
        mock_value = MagicMock()
        window = FocusedWindow(app_id=mock_value, wm_class=mock_value, process_name=mock_value)
        self.assertFalse(looks_like_terminal(window))


class TestGetFocusedWindow(unittest.TestCase):
    """Probe helpers should fail closed and parse compositor JSON."""

    def test_wayland_hyprland_active_window(self):
        payload = {"class": "kitty", "title": "zsh", "pid": 4242}
        with patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-0"}, clear=False):
            with patch("vocalinux.text_injection.focused_window.shutil.which") as mock_which:
                mock_which.side_effect = lambda cmd: "/usr/bin/" + cmd if cmd == "hyprctl" else None
                with patch("vocalinux.text_injection.focused_window.subprocess.run") as mock_run:
                    mock_run.return_value = MagicMock(returncode=0, stdout=json.dumps(payload))
                    with patch(
                        "vocalinux.text_injection.focused_window.open",
                        mock_open(read_data="kitty\n"),
                    ):
                        window = get_focused_window()
        self.assertIsNotNone(window)
        assert window is not None
        self.assertEqual(window.wm_class, "kitty")
        self.assertEqual(window.process_name, "kitty")
        self.assertTrue(looks_like_terminal(window))

    def test_wayland_niri_focused_window(self):
        payload = {"app_id": "Alacritty", "title": "nvim", "pid": 99}
        with patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-1"}, clear=False):
            with patch("vocalinux.text_injection.focused_window.shutil.which") as mock_which:
                mock_which.side_effect = lambda cmd: "/usr/bin/" + cmd if cmd == "niri" else None
                with patch("vocalinux.text_injection.focused_window.subprocess.run") as mock_run:
                    mock_run.return_value = MagicMock(returncode=0, stdout=json.dumps(payload))
                    window = get_focused_window()
        self.assertIsNotNone(window)
        assert window is not None
        self.assertEqual(window.app_id, "Alacritty")
        self.assertTrue(looks_like_terminal(window))

    def test_wayland_sway_walks_tree_for_focused_node(self):
        tree = {
            "nodes": [
                {
                    "app_id": "firefox",
                    "focused": False,
                    "nodes": [
                        {
                            "app_id": "foot",
                            "name": "zsh",
                            "focused": True,
                            "floating_nodes": [],
                            "nodes": [],
                        }
                    ],
                    "floating_nodes": [],
                }
            ],
            "floating_nodes": [],
        }
        with patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-0"}, clear=False):
            with patch("vocalinux.text_injection.focused_window.shutil.which") as mock_which:
                mock_which.side_effect = lambda cmd: "/usr/bin/" + cmd if cmd == "swaymsg" else None
                with patch("vocalinux.text_injection.focused_window.subprocess.run") as mock_run:
                    mock_run.return_value = MagicMock(returncode=0, stdout=json.dumps(tree))
                    window = get_focused_window()
        self.assertIsNotNone(window)
        assert window is not None
        self.assertEqual(window.app_id, "foot")
        self.assertTrue(looks_like_terminal(window))

    def _probe_x11(
        self, x11: FakeX11, *, tools: frozenset[str] = frozenset({"xdotool"}), comm: str = ""
    ) -> Optional[FocusedWindow]:
        """Probe a fake X11 desktop whose client process, if any, is named ``comm``."""
        with (
            patch.dict("os.environ", {"WAYLAND_DISPLAY": "", "DISPLAY": ":7"}, clear=False),
            patch(f"{_MODULE}.open", mock_open(read_data=f"{comm}\n")),
            x11.installed(tools) as self.xcb,
        ):
            return get_focused_window()

    def _probe_wm_class(self, wm_class: Optional[bytes], **window: Any) -> Optional[FocusedWindow]:
        """Probe a desktop with one window that carries this raw WM_CLASS."""
        return self._probe_x11(FakeX11({"12345": FakeWindow(wm_class, **window)}, ["12345"]))

    def test_compositor_class_with_spaces_is_not_split_into_a_terminal(self) -> None:
        """Hyprland reports one class; its last word is not a class of its own."""
        payload = json.dumps({"class": "Code Terminal", "title": "main.py"})
        with (
            patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-1"}, clear=False),
            patch(f"{_MODULE}.shutil.which", side_effect=lambda cmd: cmd == "hyprctl" or None),
            patch(f"{_MODULE}._run_text", return_value=payload),
        ):
            self.assertFalse(is_focused_window_terminal())

    def test_x11_reads_instance_and_class(self) -> None:
        x11 = FakeX11({"12345": FakeWindow(b"konsole\0Konsole\0", "zsh", "77")}, ["12345"])
        window = self._probe_x11(x11, comm="konsole")
        self.assertEqual(
            window,
            FocusedWindow(
                wm_instance="konsole", wm_class="Konsole", title="zsh", process_name="konsole"
            ),
        )
        self.xcb.xcb_connect.assert_called_once_with(b":7", None)

    def test_x11_wm_class_does_not_depend_on_xprop(self) -> None:
        """One reader everywhere: an installed xprop changes neither result nor commands."""
        for tools in ({"xdotool"}, {"xdotool", "xprop"}):
            with self.subTest(tools=tools):
                x11 = FakeX11({"12345": FakeWindow(b"code\0XTerm\0")}, ["12345"])
                window = self._probe_x11(x11, tools=frozenset(tools))
                self.assertEqual(window, FocusedWindow(wm_instance="code", wm_class="XTerm"))
                self.assertEqual({cmd[0] for cmd in x11.commands}, {"xdotool"})

    def test_x11_window_without_wm_class_is_an_empty_identity(self) -> None:
        """xdotool 3 aborts on such windows, whatever title or pid they carry (#1124).

        The result must not be None, which would disable the focus-change check.
        """
        for title, pid, comm in (("", "", ""), ("zsh", "", ""), ("", "77", "app")):
            with self.subTest(title=title, pid=pid):
                x11 = FakeX11({"2097152": FakeWindow(None, title, pid)}, ["2097152"])
                window = self._probe_x11(x11, comm=comm)
                self.assertEqual(window, FocusedWindow(title=title, process_name=comm))

    def test_x11_class_only_client_keeps_its_class(self) -> None:
        """A real X11 terminal with WM_CLASS but no title/pid must still classify."""
        window = self._probe_wm_class(b"xterm\0XTerm\0")
        self.assertEqual(window, FocusedWindow(wm_instance="xterm", wm_class="XTerm"))
        assert window is not None
        self.assertTrue(looks_like_terminal(window))

    def test_x11_terminal_class_wins_over_an_ide_instance(self) -> None:
        """The instance is free text (xterm -name code); the class names the application."""
        for raw, comm, expected in (
            (b"code\0XTerm\0", "", True),
            (b"code\0XTerm\0", "xterm", True),
            (b"code\0Org.gnome.Terminal\0", "", True),
            # Spaces in either name must not hide the class.
            (b"code\0Alacritty Dev\0", "", True),
            (b"code\0Cool Retro Term\0", "", True),
            (b"my code\0XTerm\0", "", True),
            # A custom class leaves only the instance to go by.
            (b"xterm\0WorkProfile\0", "", True),
            # An IDE class or process still means its nested terminal, not a standalone one.
            (b"code\0Code\0", "", False),
            (b"xterm\0Code\0", "", False),
            (b"code terminal\0Code - OSS\0", "", False),
            (b"code\0XTerm\0", "code", False),
            # The class is one name, not words to try one by one.
            (b"\0Code Terminal\0", "", False),
            # A free-text instance counts only as an exact terminal name.
            (b"console.cloud.google.com\0Google-chrome\0", "", False),
            (b"console.cloud.google.com\0Google-chrome\0", "chrome", False),
            (b"my-terminal\0WorkProfile\0", "", False),
            # Punctuation is not dropped: a site "tab.by" is not the terminal Tabby.
            (b"tab.by\0Google-chrome\0", "", False),
            (b"x.term\0WorkProfile\0", "", False),
            (b"Tabby\0WorkProfile\0", "", True),
        ):
            with self.subTest(raw=raw, comm=comm):
                x11 = FakeX11({"12345": FakeWindow(raw, pid="77" if comm else "")}, ["12345"])
                window = self._probe_x11(x11, comm=comm)
                assert window is not None
                self.assertEqual(looks_like_terminal(window), expected)

    def test_sway_xwayland_window_keeps_instance_apart(self) -> None:
        """Sway gives XWayland windows no app_id, only window_properties."""
        for props, expected in (
            ({"class": "WorkProfile", "instance": "xterm"}, True),
            ({"class": "", "instance": "console.cloud.google.com"}, False),
            ({"class": "Code Terminal", "instance": ""}, False),
            ({"class": "WorkProfile", "instance": " xterm "}, False),
        ):
            with self.subTest(props=props):
                tree = {"nodes": [{"focused": True, "app_id": None, "window_properties": props}]}
                with (
                    patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-1"}, clear=False),
                    patch(
                        f"{_MODULE}.shutil.which", side_effect=lambda cmd: cmd == "swaymsg" or None
                    ),
                    patch(f"{_MODULE}._run_text", return_value=json.dumps(tree)),
                ):
                    window = get_focused_window()
                assert window is not None
                self.assertEqual(window.wm_instance, props["instance"])
                self.assertEqual(looks_like_terminal(window), expected)

    def test_x11_instance_is_part_of_the_identity(self) -> None:
        """Two xterms with different instances are different targets for queued text."""
        work = FocusedWindow(wm_instance="work", wm_class="XTerm", process_name="xterm")
        home = FocusedWindow(wm_instance="home", wm_class="XTerm", process_name="xterm")
        self.assertNotEqual(work.identity_blob(), home.identity_blob())

    def test_x11_partial_and_odd_wm_class_values(self) -> None:
        for raw, instance, wm_class in (
            (b"\0XTerm\0", "", "XTerm"),
            (b"xterm\0\0", "xterm", ""),
            (b"xterm", "xterm", ""),
            (b"\0\0", "", ""),
            (b"", "", ""),
            (b"My App\0My App\0", "My App", "My App"),
            (b"a\0b\0c\0", "a", "b"),
            # Escaped, so the "rio" left after the accent is not taken for a terminal.
            ("cenário".encode() + b"\0", r"cen\xc3\xa1rio", ""),
        ):
            with self.subTest(raw=raw):
                window = self._probe_wm_class(raw)
                self.assertEqual(window, FocusedWindow(wm_instance=instance, wm_class=wm_class))
                assert window is not None
                self.assertEqual(
                    looks_like_terminal(window), "xterm" in (instance + wm_class).lower()
                )

    def test_x11_wm_class_that_is_not_text_is_ignored(self) -> None:
        window = self._probe_wm_class(b"\1\0\0\0", wm_class_format=32)
        self.assertEqual(window, FocusedWindow())

    def test_x11_window_that_vanishes_has_no_class(self) -> None:
        """The id outlives its window: the server answers BadWindow."""
        self.assertEqual(self._probe_x11(FakeX11({}, ["12345"])), FocusedWindow())
        self.xcb.free.assert_not_called()
        self.xcb.xcb_disconnect.assert_called_once_with(0x1234)

    def test_x11_connection_reads_one_property_and_is_released(self) -> None:
        self._probe_wm_class(b"xterm\0XTerm\0")
        # Predefined atom 67 is WM_CLASS; type 0 also accepts UTF8_STRING values.
        self.xcb.xcb_get_property.assert_called_once_with(0x1234, 0, 12345, 67, 0, 0, 256)
        self.xcb.free.assert_called_once()
        self.xcb.xcb_disconnect.assert_called_once_with(0x1234)

    def test_x11_refused_connection_leaves_the_class_empty(self) -> None:
        x11 = FakeX11({"12345": FakeWindow(b"xterm\0", "zsh")}, ["12345"], connected=False)
        with self.assertLogs(_MODULE, "DEBUG") as logs:
            self.assertEqual(self._probe_x11(x11), FocusedWindow(title="zsh"))
        self.assertIn("Cannot open X display ':7' to read WM_CLASS", logs.output[0])
        self.xcb.xcb_get_property.assert_not_called()
        self.xcb.xcb_disconnect.assert_called_once_with(0x1234)

    def test_read_wm_class_without_libxcb(self) -> None:
        """A missing library or symbol answers at once instead of waiting out the timeout."""
        for error in (OSError("not found"), AttributeError("not found")):
            with self.subTest(error=type(error).__name__):
                with (
                    patch("ctypes.CDLL", side_effect=error),
                    self.assertLogs(_MODULE, "DEBUG") as logs,
                ):
                    self.assertEqual(read_wm_class("12345"), ("", ""))
                self.assertEqual(
                    logs.output, [f"DEBUG:{_MODULE}:Cannot read WM_CLASS with libxcb: not found"]
                )

    def test_read_wm_class_recovers_when_its_thread_cannot_start(self) -> None:
        x11 = FakeX11({"12345": FakeWindow(b"xterm\0XTerm\0")}, ["12345"])
        with x11.installed():
            with patch(f"{_MODULE}.threading.Thread.start", side_effect=RuntimeError("no threads")):
                self.assertEqual(read_wm_class("12345"), ("", ""))
            self.assertEqual(read_wm_class("12345"), ("xterm", "XTerm"))

    def test_read_wm_class_rejects_a_malformed_window_id(self) -> None:
        with patch(f"{_MODULE}.threading.Thread") as thread:
            for window_id in ("", "0x12", "none"):
                self.assertEqual(read_wm_class(window_id), ("", ""))
        thread.assert_not_called()

    def test_read_wm_class_defaults_to_display_zero(self) -> None:
        x11 = FakeX11({"12345": FakeWindow(b"xterm\0XTerm\0")}, ["12345"])
        with patch.dict("os.environ"), x11.installed() as xcb:
            os.environ.pop("DISPLAY", None)
            self.assertEqual(read_wm_class("12345"), ("xterm", "XTerm"))
        xcb.xcb_connect.assert_called_once_with(b":0", None)

    def test_read_wm_class_gives_up_on_a_frozen_server(self) -> None:
        """libxcb has no timeout of its own, and dictation waits for this answer."""
        release = threading.Event()
        x11 = FakeX11({"12345": FakeWindow(b"xterm\0XTerm\0")}, ["12345"])
        with x11.installed() as xcb, patch(f"{_MODULE}._PROBE_TIMEOUT", 0.05):
            xcb.xcb_connect.side_effect = lambda *_args: release.wait(5) and 0x1234
            started = time.monotonic()
            try:
                with self.assertLogs(_MODULE, "DEBUG") as logs:
                    for _ in range(3):
                        self.assertEqual(read_wm_class("12345"), ("", ""))
                self.assertLess(time.monotonic() - started, 2)
                self.assertIn(
                    f"DEBUG:{_MODULE}:Timed out reading WM_CLASS of window 12345", logs.output
                )
                readers = [t for t in threading.enumerate() if t.name == "vocalinux-wm-class"]
                # Later reads wait for the blocked one instead of piling up threads.
                self.assertEqual(len(readers), 1)
                self.assertTrue(readers[0].daemon)
            finally:
                release.set()
            readers[0].join(5)
            self.assertEqual(read_wm_class("12345"), ("xterm", "XTerm"))

    def test_read_wm_class_waits_for_a_server_that_recovers(self) -> None:
        """A read that finds the earlier one still running waits for it, not skips."""
        release = threading.Event()
        x11 = FakeX11({"12345": FakeWindow(b"xterm\0XTerm\0")}, ["12345"])
        with x11.installed() as xcb, patch(f"{_MODULE}._PROBE_TIMEOUT", 0.5):
            xcb.xcb_connect.side_effect = lambda *_args: release.wait(5) and 0x1234
            try:
                self.assertEqual(read_wm_class("12345"), ("", ""))
                threading.Timer(0.1, release.set).start()
                self.assertEqual(read_wm_class("12345"), ("xterm", "XTerm"))
            finally:
                release.set()

    def test_probe_failure_returns_none(self):
        with patch("vocalinux.text_injection.focused_window.shutil.which", return_value=None):
            self.assertIsNone(get_focused_window())

    def test_is_focused_window_terminal_false_when_unknown(self):
        with patch(
            "vocalinux.text_injection.focused_window.get_focused_window",
            return_value=None,
        ):
            self.assertFalse(is_focused_window_terminal())


class TestFocusedXWaylandClientWithoutIBus(unittest.TestCase):
    """Detect XWayland clients that IBus has no input context for (#972)."""

    _MODULE = _MODULE
    _WAYLAND_ENV = {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}

    def _probe(
        self,
        outputs: dict[str, str],
        *,
        environ: Optional[bytes] = None,
        wm_class: tuple[str, str] = ("", ""),
        toolkits: frozenset[str] = frozenset(),
    ) -> bool:
        def fake_run_text(cmd: list[str], env: Optional[dict[str, str]] = None) -> str:
            return outputs.get(cmd[1], "")

        open_patch = (
            patch(f"{self._MODULE}.open", mock_open(read_data=environ))
            if environ is not None
            else patch(f"{self._MODULE}.open", side_effect=PermissionError("denied"))
        )
        with (
            patch.dict("os.environ", self._WAYLAND_ENV, clear=False),
            patch(f"{self._MODULE}.shutil.which", return_value="/usr/bin/xdotool"),
            patch(f"{self._MODULE}._run_text", side_effect=fake_run_text),
            patch(f"{self._MODULE}.read_wm_class", return_value=wm_class),
            patch(f"{self._MODULE}._process_toolkits", return_value=set(toolkits)),
            open_patch,
        ):
            return focused_xwayland_client_without_ibus()

    def test_client_without_pid_is_told_from_the_kwin_placeholder(self) -> None:
        """WM_CLASS alone decides, with no xprop installed (#1124)."""
        for wm_class, expected in ((b"xterm\0XTerm\0", True), (None, False)):
            with self.subTest(wm_class=wm_class):
                x11 = FakeX11({"2097152": FakeWindow(wm_class)}, ["2097152"])
                with patch.dict("os.environ", self._WAYLAND_ENV, clear=False), x11.installed():
                    self.assertEqual(focused_xwayland_client_without_ibus(), expected)

    def test_client_without_pid_and_half_a_wm_class_is_a_client(self) -> None:
        """Either name alone tells a client from the placeholder, which has neither."""
        for wm_class in (b"xterm\0\0", b"\0XTerm\0"):
            with self.subTest(wm_class=wm_class):
                x11 = FakeX11({"2097152": FakeWindow(wm_class)}, ["2097152"])
                with patch.dict("os.environ", self._WAYLAND_ENV, clear=False), x11.installed():
                    self.assertTrue(focused_xwayland_client_without_ibus())

    def test_client_without_im_module(self) -> None:
        outputs = {"getactivewindow": "4194311", "getwindowpid": "1234"}
        self.assertTrue(self._probe(outputs, environ=b"HOME=/home/u\0LANG=C\0"))

    def test_client_with_qt_ibus_module(self) -> None:
        outputs = {"getactivewindow": "4194311", "getwindowpid": "1234"}
        self.assertFalse(self._probe(outputs, environ=b"QT_IM_MODULE=ibus\0"))

    def test_client_with_xim_ibus(self) -> None:
        outputs = {"getactivewindow": "4194311", "getwindowpid": "1234"}
        self.assertFalse(self._probe(outputs, environ=b"XMODIFIERS=@im=ibus\0"))

    def test_gtk_client_ignores_qt_ibus_setting(self) -> None:
        outputs = {"getactivewindow": "4194311", "getwindowpid": "1234"}
        environ = b"GTK_IM_MODULE=fcitx\0QT_IM_MODULE=ibus\0"
        self.assertTrue(self._probe(outputs, environ=environ, toolkits=frozenset({"gtk"})))

    def test_qt_client_with_qt_ibus_setting(self) -> None:
        outputs = {"getactivewindow": "4194311", "getwindowpid": "1234"}
        environ = b"GTK_IM_MODULE=fcitx\0QT_IM_MODULE=ibus\0"
        self.assertFalse(self._probe(outputs, environ=environ, toolkits=frozenset({"qt"})))

    def test_unknown_toolkit_with_mixed_settings(self) -> None:
        outputs = {"getactivewindow": "4194311", "getwindowpid": "1234"}
        environ = b"GTK_IM_MODULE=fcitx\0QT_IM_MODULE=ibus\0"
        self.assertTrue(self._probe(outputs, environ=environ))

    def test_unreadable_environment_counts_as_unconnected(self) -> None:
        outputs = {"getactivewindow": "4194311", "getwindowpid": "1234"}
        self.assertTrue(self._probe(outputs))

    def test_kwin_placeholder_window_is_not_a_client(self) -> None:
        self.assertFalse(self._probe({"getactivewindow": "2097152"}))

    def test_client_without_pid_but_with_class(self) -> None:
        self.assertTrue(
            self._probe({"getactivewindow": "6291472"}, wm_class=("tkprobe", "Tkprobe"))
        )

    def test_no_active_x11_window(self) -> None:
        self.assertFalse(self._probe({}))

    def test_not_a_wayland_session(self) -> None:
        with (
            patch.dict("os.environ", {"DISPLAY": ":0"}, clear=True),
            patch(f"{self._MODULE}._run_text") as run_text,
        ):
            self.assertFalse(focused_xwayland_client_without_ibus())
        run_text.assert_not_called()

    def test_no_xdotool(self) -> None:
        with (
            patch.dict("os.environ", self._WAYLAND_ENV, clear=False),
            patch(f"{self._MODULE}.shutil.which", return_value=None),
            patch(f"{self._MODULE}._run_text") as run_text,
        ):
            self.assertFalse(focused_xwayland_client_without_ibus())
        run_text.assert_not_called()


class TestEnvironUsesIBusIm(unittest.TestCase):
    """Decide from a client's IM variables and toolkit whether it reaches IBus."""

    def test_variables(self) -> None:
        self.assertTrue(environ_uses_ibus_im({"GTK_IM_MODULE": "ibus"}))
        self.assertTrue(environ_uses_ibus_im({"QT_IM_MODULE": "IBus"}))
        self.assertTrue(environ_uses_ibus_im({"XMODIFIERS": "@im=ibus"}))
        self.assertFalse(
            environ_uses_ibus_im({"GTK_IM_MODULE": "fcitx", "XMODIFIERS": "@im=fcitx"})
        )
        self.assertFalse(environ_uses_ibus_im({}))

    def test_unknown_toolkit_needs_every_set_variable(self) -> None:
        self.assertFalse(environ_uses_ibus_im({"GTK_IM_MODULE": "fcitx", "QT_IM_MODULE": "ibus"}))
        self.assertFalse(environ_uses_ibus_im({"QT_IM_MODULE": "ibus", "XMODIFIERS": "@im=none"}))
        self.assertTrue(environ_uses_ibus_im({"GTK_IM_MODULE": "ibus", "QT_IM_MODULE": "ibus"}))

    def test_known_toolkit_uses_its_own_variable(self) -> None:
        mixed = {"GTK_IM_MODULE": "fcitx", "QT_IM_MODULE": "ibus"}
        self.assertFalse(environ_uses_ibus_im(mixed, frozenset({"gtk"})))
        self.assertTrue(environ_uses_ibus_im(mixed, frozenset({"qt"})))
        self.assertFalse(environ_uses_ibus_im(mixed, frozenset({"gtk", "qt"})))
        self.assertFalse(environ_uses_ibus_im({"XMODIFIERS": "@im=ibus"}, frozenset({"gtk"})))

    def test_xim_module_defers_to_xmodifiers(self) -> None:
        gtk = frozenset({"gtk"})
        self.assertTrue(
            environ_uses_ibus_im({"GTK_IM_MODULE": "xim", "XMODIFIERS": "@im=ibus"}, gtk)
        )
        self.assertFalse(
            environ_uses_ibus_im({"GTK_IM_MODULE": "xim", "XMODIFIERS": "@im=fcitx"}, gtk)
        )


class TestProcessToolkits(unittest.TestCase):
    """Read the GUI toolkit of a process from its mapped libraries."""

    _MODULE = "vocalinux.text_injection.focused_window"

    def test_detects_gtk_and_qt(self) -> None:
        maps = (
            "7f00 r-xp 0 08:01 1 /usr/lib/x86_64-linux-gnu/libgtk-3.so.0.2404.29\n"
            "7f01 r-xp 0 08:01 2 /usr/lib/x86_64-linux-gnu/libQt5Gui.so.5.15.3\n"
        )
        with patch(f"{self._MODULE}.open", mock_open(read_data=maps)):
            self.assertEqual(_process_toolkits("1234"), {"gtk", "qt"})

    def test_plain_xlib_client(self) -> None:
        maps = "7f00 r-xp 0 08:01 1 /usr/lib/x86_64-linux-gnu/libX11.so.6.4.0\n"
        with patch(f"{self._MODULE}.open", mock_open(read_data=maps)):
            self.assertEqual(_process_toolkits("1234"), set())

    def test_unreadable_maps(self) -> None:
        with patch(f"{self._MODULE}.open", side_effect=PermissionError("denied")):
            self.assertEqual(_process_toolkits("1234"), set())
        self.assertEqual(_process_toolkits("not-a-pid"), set())


@unittest.skipUnless(ctypes.util.find_library("xcb"), "libxcb is not installed")
class TestReadWmClassWithRealLibxcb(unittest.TestCase):
    """The ctypes signatures, which the libxcb double cannot check: a wrong one crashes."""

    def test_unreachable_display(self) -> None:
        with patch.dict("os.environ", {"DISPLAY": ":4093"}):
            self.assertEqual(read_wm_class("12345"), ("", ""))

    @unittest.skipUnless(
        all(shutil.which(tool) for tool in ("Xvfb", "xprop", "xdpyinfo")),
        "needs Xvfb, xprop and xdpyinfo",
    )
    def test_xvfb_root_window(self) -> None:
        read_fd, write_fd = os.pipe()
        # -noreset keeps the root's WM_CLASS once xprop disconnects.
        server = subprocess.Popen(
            ["Xvfb", "-displayfd", str(write_fd), "-nolisten", "tcp", "-noreset"],
            pass_fds=(write_fd,),
            stderr=subprocess.DEVNULL,
        )
        os.close(write_fd)
        try:
            with os.fdopen(read_fd) as pipe:
                display = ":" + pipe.readline().strip()
            info = subprocess.run(
                ["xdpyinfo", "-display", display], capture_output=True, text=True, check=True
            ).stdout
            match = re.search(r"root window id:\s+(0x[0-9a-f]+)", info)
            assert match is not None
            root = str(int(match.group(1), 16))
            with patch.dict("os.environ", {"DISPLAY": display}):
                self.assertEqual(read_wm_class(root), ("", ""))
                subprocess.run(
                    ["xprop", "-display", display, "-root"]
                    + ["-f", "WM_CLASS", "8s", "-set", "WM_CLASS", "xterm"],
                    check=True,
                )
                self.assertEqual(read_wm_class(root), ("xterm", ""))
                self.assertEqual(read_wm_class(str(0x1FFFFFFE)), ("", ""))  # BadWindow
        finally:
            server.terminate()
            server.wait()
