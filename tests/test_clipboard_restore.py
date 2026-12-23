"""Tests for _read_clipboard() and clipboard restore in _inject_via_clipboard_paste.

Covers the behaviour introduced in PR #588: before injecting text via the
ydotool clipboard-paste path, the existing clipboard content is saved and
restored ~300 ms after the Ctrl+V keystroke is sent.
"""

import errno
import os
import subprocess
import threading
import time
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast
from unittest.mock import MagicMock, patch


def _make_injector() -> Any:
    from vocalinux.text_injection.text_injector import DesktopEnvironment, TextInjector

    obj = cast(Any, TextInjector.__new__(TextInjector))
    obj._ibus_injector = None
    obj.environment = DesktopEnvironment.WAYLAND
    obj._session_environment = DesktopEnvironment.WAYLAND
    obj._ibus_ready = False
    obj._ibus_init_failed = False
    obj._ibus_init_thread = None
    obj._state_lock = threading.Lock()
    obj._clipboard_tool_health = {}
    obj._clipboard_timeout = 0.35
    obj._clipboard_restore_generation = 0
    obj._clipboard_restore_target = None
    return obj


class TestReadClipboard(unittest.TestCase):
    """Unit tests for the _read_clipboard() helper.

    subprocess.run is called with text=True so stdout is always a str.
    """

    def test_wl_paste_used_first_on_wayland(self):
        """On Wayland, wl-paste is the first candidate and its output is returned."""
        obj = _make_injector()
        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}):
            with patch("vocalinux.text_injection.text_injector.shutil.which") as mock_which:
                mock_which.side_effect = lambda cmd: (
                    "/usr/bin/wl-paste" if cmd == "wl-paste" else None
                )
                with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                    mock_run.return_value = MagicMock(returncode=0, stdout="copied text")
                    result = obj._read_clipboard()
        self.assertEqual(result, "copied text")
        mock_run.assert_called_once()
        self.assertEqual(
            mock_run.call_args.args[0],
            ["wl-paste", "--no-newline", "--type", "text"],
        )

    def test_skips_wl_paste_on_xwayland_fallback(self) -> None:
        """WAYLAND_XDOTOOL reads the X11 CLIPBOARD, not wl-paste."""
        from vocalinux.text_injection.text_injector import DesktopEnvironment

        obj = _make_injector()
        obj.environment = DesktopEnvironment.WAYLAND_XDOTOOL
        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}):
            with patch("vocalinux.text_injection.text_injector.shutil.which") as mock_which:
                mock_which.side_effect = lambda cmd: (
                    f"/usr/bin/{cmd}" if cmd in ("wl-paste", "xclip") else None
                )
                with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                    mock_run.return_value = MagicMock(returncode=0, stdout="from-x11")
                    result = obj._read_clipboard()
        self.assertEqual(result, "from-x11")
        mock_run.assert_called_once()
        self.assertEqual(
            mock_run.call_args.args[0],
            ["xclip", "-selection", "clipboard", "-o", "-t", "UTF8_STRING"],
        )

    def test_xclip_requests_utf8_string_target(self):
        """xclip must request UTF8_STRING so image clipboards are not read as text."""
        obj = _make_injector()
        with patch("vocalinux.text_injection.text_injector.shutil.which") as mock_which:
            mock_which.side_effect = lambda cmd: ("/usr/bin/xclip" if cmd == "xclip" else None)
            with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(returncode=0, stdout="xclip text")
                result = obj._read_clipboard()
        self.assertEqual(result, "xclip text")
        self.assertEqual(
            mock_run.call_args.args[0],
            ["xclip", "-selection", "clipboard", "-o", "-t", "UTF8_STRING"],
        )

    def test_xclip_fallback_when_wl_paste_unavailable(self):
        """Falls back to xclip when wl-paste is not installed."""
        obj = _make_injector()
        with patch("vocalinux.text_injection.text_injector.shutil.which") as mock_which:
            mock_which.side_effect = lambda cmd: ("/usr/bin/xclip" if cmd == "xclip" else None)
            with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(returncode=0, stdout="xclip text")
                result = obj._read_clipboard()
        self.assertEqual(result, "xclip text")

    def test_xsel_fallback_when_wl_paste_and_xclip_unavailable(self):
        """Falls back to xsel when wl-paste and xclip are both not installed."""
        obj = _make_injector()
        with patch("vocalinux.text_injection.text_injector.shutil.which") as mock_which:
            mock_which.side_effect = lambda cmd: ("/usr/bin/xsel" if cmd == "xsel" else None)
            with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(returncode=0, stdout="xsel text")
                result = obj._read_clipboard()
        self.assertEqual(result, "xsel text")

    def test_returns_none_when_no_tool_installed(self):
        """Returns None when no clipboard read tool is available."""
        obj = _make_injector()
        with patch("vocalinux.text_injection.text_injector.shutil.which", return_value=None):
            result = obj._read_clipboard()
        self.assertIsNone(result)

    def test_returns_none_when_tool_exits_nonzero_with_unknown_stderr(self):
        """Returns None when exit code is non-zero and stderr has no recognised empty-clipboard message."""
        obj = _make_injector()
        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}):
            with patch(
                "vocalinux.text_injection.text_injector.shutil.which",
                return_value="/usr/bin/wl-paste",
            ):
                with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                    mock_run.return_value = MagicMock(returncode=1, stdout="", stderr="some error")
                    result = obj._read_clipboard()
        self.assertIsNone(result)

    def test_returns_none_and_does_not_raise_on_timeout(self):
        """Returns None without raising when the clipboard tool times out."""
        obj = _make_injector()
        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}):
            with patch(
                "vocalinux.text_injection.text_injector.shutil.which",
                return_value="/usr/bin/wl-paste",
            ):
                with patch(
                    "vocalinux.text_injection.text_injector.subprocess.run",
                    side_effect=subprocess.TimeoutExpired("wl-paste", 1.0),
                ):
                    result = obj._read_clipboard()
        self.assertIsNone(result)

    def test_returns_none_and_does_not_raise_on_oserror(self):
        """Returns None without raising when subprocess raises OSError."""
        obj = _make_injector()
        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}):
            with patch(
                "vocalinux.text_injection.text_injector.shutil.which",
                return_value="/usr/bin/wl-paste",
            ):
                with patch(
                    "vocalinux.text_injection.text_injector.subprocess.run",
                    side_effect=OSError("not found"),
                ):
                    result = obj._read_clipboard()
        self.assertIsNone(result)

    def test_tries_next_tool_after_failure(self):
        """When the first tool fails, the next candidate is tried."""
        obj = _make_injector()
        with patch("vocalinux.text_injection.text_injector.shutil.which") as mock_which:
            mock_which.side_effect = lambda cmd: (
                "/usr/bin/" + cmd if cmd in ("wl-paste", "xclip") else None
            )
            with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                mock_run.side_effect = [
                    MagicMock(returncode=1, stdout=""),  # wl-paste fails
                    MagicMock(returncode=0, stdout="via xclip"),  # xclip succeeds
                ]
                result = obj._read_clipboard()
        self.assertEqual(result, "via xclip")

    def test_returns_arabic_text(self):
        """Correctly returns multi-byte UTF-8 content such as Arabic text."""
        obj = _make_injector()
        arabic = "مرحبا بالعالم"
        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}):
            with patch(
                "vocalinux.text_injection.text_injector.shutil.which",
                return_value="/usr/bin/wl-paste",
            ):
                with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                    mock_run.return_value = MagicMock(returncode=0, stdout=arabic)
                    result = obj._read_clipboard()
        self.assertEqual(result, arabic)

    def test_wl_paste_used_as_fallback_on_x11(self):
        """On X11, wl-paste is added as a last-resort candidate (XWayland environments)."""
        from vocalinux.text_injection.text_injector import DesktopEnvironment

        obj = _make_injector()
        obj._session_environment = DesktopEnvironment.X11
        with patch.dict(os.environ, {"XDG_SESSION_TYPE": "x11", "WAYLAND_DISPLAY": ""}):
            with patch(
                "vocalinux.text_injection.text_injector.shutil.which",
                return_value="/usr/bin/wl-paste",
            ):
                with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                    mock_run.return_value = MagicMock(returncode=0, stdout="x11 clipboard")
                    result = obj._read_clipboard()
        self.assertEqual(result, "x11 clipboard")


@contextmanager
def _joined_restore_workers() -> Iterator[None]:
    """Finish real restore workers before the enclosing clipboard mocks exit."""
    started: list[threading.Thread] = []
    original_start = threading.Thread.start

    def capture_start(worker: threading.Thread) -> None:
        original_start(worker)
        started.append(worker)

    with patch.object(threading.Thread, "start", capture_start):
        try:
            yield
        finally:
            for worker in started:
                worker.join(timeout=3)
            assert not any(worker.is_alive() for worker in started), "restore worker leaked"


class TestClipboardRestoreAfterInjection(unittest.TestCase):
    """Behavioural tests for the save/restore logic in _inject_via_clipboard_paste."""

    def test_clipboard_restored_to_previous_content(self):
        """Previous clipboard content is written back ~300ms after injection."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        copy_calls: list[str] = []

        # First read: saves previous content. Second read (inside _restore): clipboard
        # still holds injected text, confirming the user hasn't copied anything else.
        with patch.object(
            obj, "_read_clipboard", side_effect=["original clipboard", "injected text"]
        ):
            with patch.object(
                obj, "_copy_to_clipboard", side_effect=lambda t, **kw: copy_calls.append(t) or True
            ):
                with patch.object(
                    obj,
                    "_ydotool_ctrl_v_command",
                    return_value=["ydotool", "key", "ctrl+v"],
                ):
                    with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                        with patch(
                            "vocalinux.text_injection.text_injector.subprocess.run",
                            return_value=MagicMock(returncode=0),
                        ):
                            with _joined_restore_workers():
                                result = obj._inject_via_clipboard_paste("injected text")

        self.assertTrue(result)
        self.assertEqual(copy_calls[0], "injected text")
        self.assertEqual(copy_calls[-1], "original clipboard")

    def test_read_clipboard_is_called_before_overwriting(self):
        """_read_clipboard must be called first, before _copy_to_clipboard."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        call_order: list[str] = []

        with patch.object(
            obj,
            "_read_clipboard",
            side_effect=lambda **kw: call_order.append("read") or "prev",
        ):
            with patch.object(
                obj,
                "_copy_to_clipboard",
                side_effect=lambda t, **kw: call_order.append(f"copy:{t}") or True,
            ):
                with patch.object(
                    obj,
                    "_ydotool_ctrl_v_command",
                    return_value=["ydotool", "key", "ctrl+v"],
                ):
                    with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                        with patch(
                            "vocalinux.text_injection.text_injector.subprocess.run",
                            return_value=MagicMock(returncode=0),
                        ):
                            with _joined_restore_workers():
                                obj._inject_via_clipboard_paste("text")

        self.assertEqual(call_order[0], "read", "read must happen before any copy")
        self.assertIn("copy:text", call_order)

    def test_no_restore_when_clipboard_was_empty(self):
        """No restore is attempted when _read_clipboard() returns None (clipboard empty)."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        copy_calls: list[str] = []

        with patch.object(obj, "_read_clipboard", return_value=None):
            with patch.object(
                obj,
                "_copy_to_clipboard",
                side_effect=lambda t, **kw: copy_calls.append(t) or True,
            ):
                with patch.object(
                    obj,
                    "_ydotool_ctrl_v_command",
                    return_value=["ydotool", "key", "ctrl+v"],
                ):
                    with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                        with patch(
                            "vocalinux.text_injection.text_injector.subprocess.run",
                            return_value=MagicMock(returncode=0),
                        ):
                            result = obj._inject_via_clipboard_paste("text")
                            time.sleep(0.5)

        self.assertTrue(result)
        # Only one call: the injection. No second call for restore.
        self.assertEqual(copy_calls, ["text"])

    def test_no_restore_when_copy_to_clipboard_setting_enabled(self):
        """No restore when the user has opted-in to keeping dictated text in clipboard.

        When copy_to_clipboard=true, the user explicitly wants the dictated text
        to stay in the clipboard after injection. Restoring the old content would
        silently undo that preference.
        """
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        copy_calls: list[str] = []

        with patch.object(obj, "_read_clipboard", return_value="old clipboard"):
            with patch.object(
                obj,
                "_copy_to_clipboard",
                side_effect=lambda t, **kw: copy_calls.append(t) or True,
            ):
                with patch.object(
                    obj,
                    "_ydotool_ctrl_v_command",
                    return_value=["ydotool", "key", "ctrl+v"],
                ):
                    with patch.object(obj, "_should_copy_to_clipboard", return_value=True):
                        with patch(
                            "vocalinux.text_injection.text_injector.subprocess.run",
                            return_value=MagicMock(returncode=0),
                        ):
                            result = obj._inject_via_clipboard_paste("dictated text")
                            time.sleep(0.5)

        self.assertTrue(result)
        # Only one copy call — the injection. The old content must NOT be restored.
        self.assertEqual(copy_calls, ["dictated text"])

    def test_clipboard_restored_when_ctrl_v_fails(self):
        """Clipboard is restored immediately when Ctrl+V fails, not silently lost."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        copy_calls: list[str] = []

        with patch.object(obj, "_read_clipboard", return_value="prev"):
            with patch.object(
                obj,
                "_copy_to_clipboard",
                side_effect=lambda t, **kw: copy_calls.append(t) or True,
            ):
                with patch.object(
                    obj,
                    "_ydotool_ctrl_v_command",
                    return_value=["ydotool", "key", "ctrl+v"],
                ):
                    with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                        with patch(
                            "vocalinux.text_injection.text_injector.subprocess.run",
                            side_effect=subprocess.CalledProcessError(1, ["ydotool", "key"]),
                        ):
                            result = obj._inject_via_clipboard_paste("text")
                            time.sleep(0.5)

        self.assertFalse(result)
        # First copy: injection; second copy: immediate restore after paste failure
        self.assertEqual(copy_calls, ["text", "prev"])

    def test_restore_thread_is_a_daemon(self) -> None:
        """The restore thread is a daemon so it never blocks interpreter shutdown."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        started: list[threading.Thread] = []
        original_start = threading.Thread.start

        def capture_start(self_t: threading.Thread) -> None:
            started.append(self_t)
            original_start(self_t)

        with patch.object(obj, "_read_clipboard", return_value="prev"):
            with patch.object(obj, "_copy_to_clipboard", return_value=True):
                with patch.object(
                    obj,
                    "_ydotool_ctrl_v_command",
                    return_value=["ydotool", "key", "ctrl+v"],
                ):
                    with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                        with patch(
                            "vocalinux.text_injection.text_injector.subprocess.run",
                            return_value=MagicMock(returncode=0),
                        ):
                            with patch.object(threading.Thread, "start", capture_start):
                                obj._inject_via_clipboard_paste("text")
                                # Keep the clipboard mocks installed until the
                                # real worker exits, not merely until start().
                                for worker in started:
                                    worker.join(timeout=3)
                                    self.assertFalse(worker.is_alive(), "restore worker leaked")

        self.assertEqual(len(started), 1, "exactly one restore thread should start")
        self.assertTrue(started[0].daemon, "restore thread must be a daemon")

    def test_arabic_content_is_preserved(self):
        """Clipboard content containing Arabic text is correctly restored."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        copy_calls: list[str] = []
        arabic_previous = "نص عربي سابق"

        with patch.object(obj, "_read_clipboard", side_effect=[arabic_previous, "مرحبا"]):
            with patch.object(
                obj,
                "_copy_to_clipboard",
                side_effect=lambda t, **kw: copy_calls.append(t) or True,
            ):
                with patch.object(
                    obj,
                    "_ydotool_ctrl_v_command",
                    return_value=["ydotool", "key", "ctrl+v"],
                ):
                    with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                        with patch(
                            "vocalinux.text_injection.text_injector.subprocess.run",
                            return_value=MagicMock(returncode=0),
                        ):
                            obj._inject_via_clipboard_paste("مرحبا")
                            time.sleep(0.5)

        self.assertEqual(copy_calls[-1], arabic_previous)

    def test_restore_failure_is_handled_gracefully(self):
        """No exception when _copy_to_clipboard returns False during restore."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        copy_calls: list[str] = []

        def fake_copy(t: str, **kwargs) -> bool:
            copy_calls.append(t)
            # injection copy succeeds; restore copy fails
            return t != "previous_content"

        with patch.object(
            obj, "_read_clipboard", side_effect=["previous_content", "injected text"]
        ):
            with patch.object(obj, "_copy_to_clipboard", side_effect=fake_copy):
                with patch.object(
                    obj,
                    "_ydotool_ctrl_v_command",
                    return_value=["ydotool", "key", "ctrl+v"],
                ):
                    with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                        with patch(
                            "vocalinux.text_injection.text_injector.subprocess.run",
                            return_value=MagicMock(returncode=0),
                        ):
                            result = obj._inject_via_clipboard_paste("injected text")
                            time.sleep(0.5)

        self.assertTrue(result)
        # The restore attempt was made but failed — no exception raised
        self.assertIn("previous_content", copy_calls)

    def test_clipboard_restored_immediately_when_paste_fails(self):
        """Original clipboard is restored right away when Ctrl+V fails, not after 300ms."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        copy_calls: list[str] = []

        with patch.object(obj, "_read_clipboard", return_value="original content"):
            with patch.object(
                obj,
                "_copy_to_clipboard",
                side_effect=lambda t, **kw: copy_calls.append(t) or True,
            ):
                with patch.object(
                    obj,
                    "_ydotool_ctrl_v_command",
                    return_value=["ydotool", "key", "ctrl+v"],
                ):
                    with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                        with patch(
                            "vocalinux.text_injection.text_injector.subprocess.run",
                            side_effect=subprocess.CalledProcessError(1, ["ydotool", "key"]),
                        ):
                            result = obj._inject_via_clipboard_paste("injected text")

        self.assertFalse(result)
        # First copy: injected text; second copy: immediate restore after failure
        self.assertEqual(copy_calls, ["injected text", "original content"])

    def test_no_restore_when_paste_fails_and_clipboard_was_unreadable(self):
        """No restore attempted when Ctrl+V fails and clipboard could not be read."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        copy_calls: list[str] = []

        with patch.object(obj, "_read_clipboard", return_value=None):
            with patch.object(
                obj,
                "_copy_to_clipboard",
                side_effect=lambda t, **kw: copy_calls.append(t) or True,
            ):
                with patch.object(
                    obj,
                    "_ydotool_ctrl_v_command",
                    return_value=["ydotool", "key", "ctrl+v"],
                ):
                    with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                        with patch(
                            "vocalinux.text_injection.text_injector.subprocess.run",
                            side_effect=subprocess.CalledProcessError(1, ["ydotool", "key"]),
                        ):
                            result = obj._inject_via_clipboard_paste("text")

        self.assertFalse(result)
        # Only injection copy — no restore since clipboard was unreadable
        self.assertEqual(copy_calls, ["text"])

    def test_empty_clipboard_is_cleared_after_injection(self):
        """When clipboard was empty, _clear_clipboard() is called instead of copy("")."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        clear_called: list[bool] = []

        with patch.object(obj, "_read_clipboard", side_effect=["", "new text"]):
            with patch.object(obj, "_copy_to_clipboard", return_value=True):
                with patch.object(
                    obj,
                    "_clear_clipboard",
                    side_effect=lambda **kw: clear_called.append(True) or True,
                ):
                    with patch.object(
                        obj,
                        "_ydotool_ctrl_v_command",
                        return_value=["ydotool", "key", "ctrl+v"],
                    ):
                        with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                            with patch(
                                "vocalinux.text_injection.text_injector.subprocess.run",
                                return_value=MagicMock(returncode=0),
                            ):
                                result = obj._inject_via_clipboard_paste("new text")
                                time.sleep(0.5)

        self.assertTrue(result)
        self.assertTrue(
            clear_called, "_clear_clipboard() must be called for empty previous content"
        )

    def test_restore_skipped_when_clipboard_changed_during_delay(self):
        """Restore is skipped if the user copied something else during the 300ms window."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        copy_calls: list[str] = []

        # First read: previous content. Second read (inside _restore): user copied "new thing"
        with patch.object(obj, "_read_clipboard", side_effect=["original", "new thing"]):
            with patch.object(
                obj,
                "_copy_to_clipboard",
                side_effect=lambda t, **kw: copy_calls.append(t) or True,
            ):
                with patch.object(
                    obj,
                    "_ydotool_ctrl_v_command",
                    return_value=["ydotool", "key", "ctrl+v"],
                ):
                    with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                        with patch(
                            "vocalinux.text_injection.text_injector.subprocess.run",
                            return_value=MagicMock(returncode=0),
                        ):
                            result = obj._inject_via_clipboard_paste("injected text")
                            time.sleep(0.5)

        self.assertTrue(result)
        # Only the injection copy — restore was skipped because clipboard changed
        self.assertEqual(copy_calls, ["injected text"])

    def test_restore_proceeds_when_clipboard_unchanged(self):
        """Restore fires when clipboard still holds the injected text after 300ms."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        copy_calls: list[str] = []

        # First read: previous content. Second read (inside _restore): still the injected text
        with patch.object(obj, "_read_clipboard", side_effect=["original", "injected text"]):
            with patch.object(
                obj,
                "_copy_to_clipboard",
                side_effect=lambda t, **kw: copy_calls.append(t) or True,
            ):
                with patch.object(
                    obj,
                    "_ydotool_ctrl_v_command",
                    return_value=["ydotool", "key", "ctrl+v"],
                ):
                    with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                        with patch(
                            "vocalinux.text_injection.text_injector.subprocess.run",
                            return_value=MagicMock(returncode=0),
                        ):
                            result = obj._inject_via_clipboard_paste("injected text")
                            time.sleep(0.5)

        self.assertTrue(result)
        self.assertEqual(copy_calls, ["injected text", "original"])


class TestClearClipboard(unittest.TestCase):
    """Unit tests for the _clear_clipboard() helper."""

    def test_wl_copy_clear_flag_used(self):
        """Uses 'wl-copy --clear' on Wayland."""
        obj = _make_injector()
        with patch(
            "vocalinux.text_injection.text_injector.shutil.which", return_value="/usr/bin/wl-copy"
        ):
            with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(returncode=0)
                result = obj._clear_clipboard()
        self.assertTrue(result)
        cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd, ["wl-copy", "--clear"])

    def test_xsel_clear_flag_used(self):
        """Uses 'xsel --clipboard --clear' when xsel is available."""
        obj = _make_injector()
        obj._session_environment = None
        with patch(
            "vocalinux.text_injection.text_injector.shutil.which",
            side_effect=lambda cmd: "/usr/bin/xsel" if cmd == "xsel" else None,
        ):
            with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(returncode=0)
                with patch.dict("os.environ", {"XDG_SESSION_TYPE": "x11", "WAYLAND_DISPLAY": ""}):
                    result = obj._clear_clipboard()
        self.assertTrue(result)
        cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd, ["xsel", "--clipboard", "--clear"])

    def test_xclip_empty_input_used(self):
        """Uses xclip with empty input when xclip is the only available tool."""
        obj = _make_injector()
        obj._session_environment = None
        with patch(
            "vocalinux.text_injection.text_injector.shutil.which",
            side_effect=lambda cmd: "/usr/bin/xclip" if cmd == "xclip" else None,
        ):
            with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(returncode=0)
                with patch.dict("os.environ", {"XDG_SESSION_TYPE": "x11", "WAYLAND_DISPLAY": ""}):
                    result = obj._clear_clipboard()
        self.assertTrue(result)
        call_kwargs = mock_run.call_args
        self.assertEqual(call_kwargs[0][0], ["xclip", "-selection", "clipboard"])

    def test_skips_unhealthy_tool_and_tries_next(self):
        """Skips a tool marked unhealthy; returns False when it was the only tool."""
        obj = _make_injector()
        obj._clipboard_tool_health["wl-copy"] = False
        with patch(
            "vocalinux.text_injection.text_injector.shutil.which",
            side_effect=lambda cmd: "/usr/bin/wl-copy" if cmd == "wl-copy" else None,
        ):
            with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                result = obj._clear_clipboard()
        self.assertFalse(result)
        mock_run.assert_not_called()

    def test_exception_falls_through_to_next_tool(self):
        """When one tool throws, the next candidate is tried."""
        obj = _make_injector()
        obj._session_environment = None
        with patch(
            "vocalinux.text_injection.text_injector.shutil.which",
            side_effect=lambda cmd: "/usr/bin/" + cmd if cmd in ("xclip", "xsel") else None,
        ):
            with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                mock_run.side_effect = [
                    subprocess.CalledProcessError(1, ["xclip"]),  # xclip fails
                    MagicMock(returncode=0),  # xsel succeeds
                ]
                with patch.dict("os.environ", {"XDG_SESSION_TYPE": "x11", "WAYLAND_DISPLAY": ""}):
                    result = obj._clear_clipboard()
        self.assertTrue(result)

    def test_clear_called_when_paste_fails_and_clipboard_was_empty(self):
        """_clear_clipboard() is called immediately when paste fails and clipboard was empty."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        clear_called: list[bool] = []

        with patch.object(obj, "_read_clipboard", return_value=""):
            with patch.object(obj, "_copy_to_clipboard", return_value=True):
                with patch.object(
                    obj,
                    "_clear_clipboard",
                    side_effect=lambda **kw: clear_called.append(True) or True,
                ):
                    with patch.object(
                        obj,
                        "_ydotool_ctrl_v_command",
                        return_value=["ydotool", "key", "ctrl+v"],
                    ):
                        with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                            with patch(
                                "vocalinux.text_injection.text_injector.subprocess.run",
                                side_effect=subprocess.CalledProcessError(1, ["ydotool", "key"]),
                            ):
                                result = obj._inject_via_clipboard_paste("text")

        self.assertFalse(result)
        self.assertTrue(
            clear_called,
            "_clear_clipboard() must be called when paste fails with empty previous clipboard",
        )

    def test_returns_false_when_no_tool_available(self):
        """Returns False when no clipboard tool is installed."""
        obj = _make_injector()
        with patch("vocalinux.text_injection.text_injector.shutil.which", return_value=None):
            result = obj._clear_clipboard()
        self.assertFalse(result)


class TestReadClipboardEmptyDetection(unittest.TestCase):
    """Tests for _read_clipboard() detecting empty clipboard via stderr patterns."""

    def test_wl_paste_nothing_is_copied_returns_empty_string(self):
        """Returns '' when wl-paste stderr says 'Nothing is copied'."""
        obj = _make_injector()
        with patch("shutil.which", return_value="/usr/bin/wl-paste"):
            with patch(
                "vocalinux.text_injection.text_injector.subprocess.run",
                return_value=MagicMock(returncode=1, stdout="", stderr="Nothing is copied"),
            ):
                result = obj._read_clipboard()
        self.assertEqual(result, "")

    def test_xclip_target_not_available_returns_none(self):
        """xclip 'target not available' means no text — not an empty clipboard.

        Image/file clipboards produce this message for UTF8_STRING. Returning
        '' would cause a clear that destroys non-text data; skip restore instead.
        """
        obj = _make_injector()
        obj._session_environment = None  # non-Wayland so xclip is tried
        with patch(
            "shutil.which", side_effect=lambda cmd: "/usr/bin/xclip" if cmd == "xclip" else None
        ):
            with patch(
                "vocalinux.text_injection.text_injector.subprocess.run",
                return_value=MagicMock(
                    returncode=1, stdout="", stderr="Error: target UTF8_STRING not available"
                ),
            ):
                with patch.dict("os.environ", {"XDG_SESSION_TYPE": "x11", "WAYLAND_DISPLAY": ""}):
                    result = obj._read_clipboard()
        self.assertIsNone(result)

    def test_wl_paste_empty_falls_through_to_xclip_text(self):
        """Empty Wayland clipboard must not skip an X11 backend that still has text."""
        obj = _make_injector()
        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}):
            with patch("vocalinux.text_injection.text_injector.shutil.which") as mock_which:
                mock_which.side_effect = lambda cmd: (
                    "/usr/bin/" + cmd if cmd in ("wl-paste", "xclip") else None
                )
                with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
                    mock_run.side_effect = [
                        MagicMock(returncode=1, stdout="", stderr="Nothing is copied"),
                        MagicMock(returncode=0, stdout="x11 text"),
                    ]
                    result = obj._read_clipboard()
        self.assertEqual(result, "x11 text")

    def test_non_empty_clipboard_error_still_returns_none(self):
        """A non-zero exit code with unknown stderr does not trigger empty detection."""
        obj = _make_injector()
        with patch("shutil.which", return_value=None):
            result = obj._read_clipboard()
        self.assertIsNone(result)


class TestOverlappingClipboardRestore(unittest.TestCase):
    """Overlapping pastes must restore the original pre-first-injection content."""

    def test_overlapping_pastes_restore_original_clipboard(self):
        """Second paste within the restore window must not restore intermediate text."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        copy_calls: list[str] = []
        # First paste saves "URL". Second paste would naively save "hello" (still on
        # clipboard); pending-target must keep restoring to "URL".
        read_values = iter(["URL", "world"])

        with patch.object(obj, "_read_clipboard", side_effect=lambda **kw: next(read_values)):
            with patch.object(
                obj, "_copy_to_clipboard", side_effect=lambda t, **kw: copy_calls.append(t) or True
            ):
                with patch.object(
                    obj,
                    "_ydotool_ctrl_v_command",
                    return_value=["ydotool", "key", "ctrl+v"],
                ):
                    with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                        with patch(
                            "vocalinux.text_injection.text_injector.subprocess.run",
                            return_value=MagicMock(returncode=0),
                        ):
                            self.assertTrue(obj._inject_via_clipboard_paste("hello"))
                            self.assertTrue(obj._inject_via_clipboard_paste("world"))
                            time.sleep(0.5)

        self.assertEqual(copy_calls[0], "hello")
        self.assertEqual(copy_calls[1], "world")
        self.assertEqual(copy_calls[-1], "URL")
        self.assertNotIn("hello", copy_calls[2:])
        self.assertIsNone(obj._clipboard_restore_target)

    def test_failed_older_paste_does_not_restore_over_newer(self) -> None:
        """A stale paste failure must not rewind the clipboard over a newer copy."""
        obj = _make_injector()
        copy_calls: list[str] = []
        nested = {"done": False}

        def run_side_effect(cmd, **kwargs):
            if not nested["done"]:
                nested["done"] = True
                self.assertTrue(obj._inject_via_clipboard_paste("world"))
                raise subprocess.CalledProcessError(1, cmd)
            return MagicMock(returncode=0)

        with patch.object(obj, "_read_clipboard", side_effect=["URL", "hello"]):
            with patch.object(
                obj, "_copy_to_clipboard", side_effect=lambda t, **kw: copy_calls.append(t) or True
            ):
                with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                    with patch.object(obj, "_should_use_terminal_paste", return_value=False):
                        with patch.object(
                            obj,
                            "_clipboard_paste_command",
                            return_value=["ydotool", "key", "ctrl+v"],
                        ):
                            with patch("threading.Thread"):
                                with patch(
                                    "vocalinux.text_injection.text_injector.subprocess.run",
                                    side_effect=run_side_effect,
                                ):
                                    self.assertFalse(obj._inject_via_clipboard_paste("hello"))
                                    # Stale failure must not rewind to "URL" over "world".
                                    self.assertEqual(copy_calls, ["hello", "world"])
                                    self.assertNotIn("URL", copy_calls)

    def test_stale_failure_does_not_lose_original_clipboard(self) -> None:
        """Newer overlapping restore must still land on the pre-first clipboard.

        If the older paste fails after generation moved on, skipping its
        restore must not strand the newer thread on intermediate dictated text.
        """
        obj = _make_injector()
        copy_calls: list[str] = []
        nested = {"done": False}

        def run_side_effect(cmd, **kwargs):
            if not nested["done"]:
                nested["done"] = True
                self.assertTrue(obj._inject_via_clipboard_paste("world"))
                raise subprocess.CalledProcessError(1, cmd)
            return MagicMock(returncode=0)

        with patch.object(obj, "_read_clipboard", side_effect=["URL", "world"]):
            with patch.object(
                obj, "_copy_to_clipboard", side_effect=lambda t, **kw: copy_calls.append(t) or True
            ):
                with patch.object(obj, "_should_copy_to_clipboard", return_value=False):
                    with patch.object(obj, "_should_use_terminal_paste", return_value=False):
                        with patch.object(
                            obj,
                            "_clipboard_paste_command",
                            return_value=["ydotool", "key", "ctrl+v"],
                        ):
                            with patch(
                                "vocalinux.text_injection.text_injector.subprocess.run",
                                side_effect=run_side_effect,
                            ):
                                self.assertFalse(obj._inject_via_clipboard_paste("hello"))
                                time.sleep(0.5)

        self.assertEqual(copy_calls[0], "hello")
        self.assertEqual(copy_calls[1], "world")
        self.assertEqual(copy_calls[-1], "URL")
        self.assertNotIn("hello", copy_calls[2:])
        self.assertIsNone(obj._clipboard_restore_target)


class TestSensitivePasteCopy(unittest.TestCase):
    """The transient paste-injection copy is marked wl-copy --sensitive."""

    def _run_paste(self, obj: Any, copy_to_clipboard: bool) -> list:
        copy_kwargs: list = []
        restored = threading.Event()

        def fake_copy(t: str, **kw: Any) -> bool:
            copy_kwargs.append((t, kw))
            if t == "original":
                restored.set()
            return True

        with patch.object(obj, "_read_clipboard", side_effect=["original", "injected text"]):
            with patch.object(obj, "_copy_to_clipboard", side_effect=fake_copy):
                with patch.object(
                    obj, "_ydotool_ctrl_v_command", return_value=["ydotool", "key", "ctrl+v"]
                ):
                    with patch.object(
                        obj, "_should_copy_to_clipboard", return_value=copy_to_clipboard
                    ):
                        with patch(
                            "vocalinux.text_injection.text_injector.subprocess.run",
                            return_value=MagicMock(returncode=0),
                        ):
                            self.assertTrue(obj._inject_via_clipboard_paste("injected text"))
                            if not copy_to_clipboard:
                                # The restore runs on a background thread; wait for it
                                # while the patches are still active.
                                self.assertTrue(restored.wait(timeout=5), "never restored")
        return copy_kwargs

    def test_paste_copy_is_sensitive_and_restore_is_not(self) -> None:
        """Injection copy asks for --sensitive; the restored user content does not."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        calls = self._run_paste(obj, copy_to_clipboard=False)
        self.assertEqual(calls[0], ("injected text", {"tools": None, "sensitive": True}))
        self.assertEqual(calls[-1][0], "original")
        self.assertFalse(calls[-1][1].get("sensitive", False))

    def test_copy_to_clipboard_setting_keeps_copy_non_sensitive(self) -> None:
        """With copy_to_clipboard on, the dictated text is a real, history-worthy copy."""
        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        calls = self._run_paste(obj, copy_to_clipboard=True)
        self.assertEqual(calls, [("injected text", {"tools": None, "sensitive": False})])

    def _wl_copy_cmd(self, obj: Any, sensitive: bool) -> list:
        with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            self.assertTrue(obj._run_clipboard_command("wl-copy", "hello", sensitive=sensitive))
        return mock_run.call_args[0][0]

    def test_wl_copy_gets_sensitive_flag_when_supported(self) -> None:
        obj = _make_injector()
        obj._wl_copy_sensitive_supported = True
        self.assertEqual(self._wl_copy_cmd(obj, True), ["wl-copy", "--sensitive", "--", "hello"])

    def test_wl_copy_omits_flag_on_old_wl_clipboard(self) -> None:
        obj = _make_injector()
        obj._wl_copy_sensitive_supported = False
        self.assertEqual(self._wl_copy_cmd(obj, True), ["wl-copy", "--", "hello"])

    def test_wl_copy_omits_flag_when_not_sensitive(self) -> None:
        obj = _make_injector()
        with patch.object(obj, "_wl_copy_supports_sensitive") as probe:
            self.assertEqual(self._wl_copy_cmd(obj, False), ["wl-copy", "--", "hello"])
        probe.assert_not_called()

    def test_wl_copy_passes_dash_text_as_text(self) -> None:
        obj = _make_injector()
        with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            self.assertTrue(obj._run_clipboard_command("wl-copy", "- a note"))
        self.assertEqual(mock_run.call_args[0][0], ["wl-copy", "--", "- a note"])

    def test_copy_to_clipboard_forwards_sensitive_to_each_tool(self) -> None:
        """A tool that declines falls through to the next with the same hint."""
        obj = _make_injector()
        with patch.object(obj, "_run_clipboard_command", side_effect=[False, True]) as run:
            self.assertTrue(obj._copy_to_clipboard("hi", tools=["xsel", "wl-copy"], sensitive=True))
        self.assertEqual(
            [c.args + (c.kwargs["sensitive"],) for c in run.call_args_list],
            [("xsel", "hi", True), ("wl-copy", "hi", True)],
        )

    def test_public_copy_uses_the_session_tools_and_is_not_sensitive(self) -> None:
        """Snippets the user copies by hand may stay in clipboard history."""
        obj = _make_injector()
        with (
            patch.object(obj, "_get_clipboard_tools", return_value=["wl-copy"]),
            patch.object(obj, "_run_clipboard_command", return_value=True) as run,
        ):
            self.assertTrue(obj.copy_to_clipboard("hi"))
        run.assert_called_once_with("wl-copy", "hi", sensitive=False)

    def test_public_copy_reports_failure_without_tools(self) -> None:
        obj = _make_injector()
        with patch.object(obj, "_get_clipboard_tools", return_value=[]):
            self.assertFalse(obj.copy_to_clipboard("hi"))

    def test_copy_tries_the_next_tool_when_one_cannot_take_the_text(self) -> None:
        """Too long for an argument (E2BIG) or not encodable in the locale."""
        errors = [
            OSError(errno.E2BIG, "Argument list too long"),
            UnicodeEncodeError("ascii", "\u00fc", 0, 1, "ordinal not in range(128)"),
        ]
        for error in errors:
            with self.subTest(error=type(error).__name__):
                obj = _make_injector()
                with (
                    patch.object(obj, "_get_clipboard_tools", return_value=["wl-copy", "xclip"]),
                    patch.object(obj, "_run_clipboard_command", side_effect=[error, True]) as run,
                ):
                    self.assertTrue(obj.copy_to_clipboard("hi"))
                self.assertEqual(
                    [call.args[0] for call in run.call_args_list], ["wl-copy", "xclip"]
                )
                # The tool itself works, so shorter text may still use it.
                self.assertIsNot(obj._clipboard_tool_health.get("wl-copy"), False)

    def test_dictation_is_not_typed_when_the_paste_copy_cannot_take_the_text(self) -> None:
        """Typing instead would scramble the text on non-US layouts."""
        obj = _make_injector()
        with (
            patch.object(obj, "_read_clipboard", return_value="before"),
            patch.object(obj, "_get_clipboard_tools", return_value=["wl-copy"]),
            patch.object(
                obj,
                "_run_clipboard_command",
                side_effect=OSError(errno.E2BIG, "Argument list too long"),
            ),
            self.assertRaises(OSError),
        ):
            obj._inject_via_clipboard_paste("hi")

    def test_failed_copy_keeps_the_text_out_of_the_log(self) -> None:
        """wl-copy gets the text as an argument, which these errors print."""
        cmd = ["wl-copy", "--", "my secret note"]
        errors = [
            subprocess.CalledProcessError(1, cmd),
            subprocess.TimeoutExpired(cmd, 0.35),
        ]
        for error in errors:
            with self.subTest(error=type(error).__name__):
                obj = _make_injector()
                with (
                    patch.object(obj, "_get_clipboard_tools", return_value=["wl-copy"]),
                    patch.object(obj, "_run_clipboard_command", side_effect=error),
                    self.assertLogs(
                        "vocalinux.text_injection.text_injector", level="WARNING"
                    ) as logs,
                ):
                    self.assertFalse(obj.copy_to_clipboard("my secret note"))
                self.assertNotIn("secret", "\n".join(logs.output))
                self.assertIn("wl-copy", logs.output[0])

    def test_probe_reads_help_and_caches(self) -> None:
        obj = _make_injector()
        help_out = MagicMock(
            stdout="  -s, --sensitive   Hint that the content is sensitive.", stderr=""
        )
        with patch(
            "vocalinux.text_injection.text_injector.subprocess.run", return_value=help_out
        ) as mock_run:
            self.assertTrue(obj._wl_copy_supports_sensitive())
            self.assertTrue(obj._wl_copy_supports_sensitive())
        mock_run.assert_called_once()
        self.assertEqual(mock_run.call_args[0][0], ["wl-copy", "--help"])

    def test_probe_false_when_help_lacks_flag_or_fails(self) -> None:
        obj = _make_injector()
        with patch(
            "vocalinux.text_injection.text_injector.subprocess.run",
            return_value=MagicMock(stdout="Usage: wl-copy [options] text", stderr=""),
        ):
            self.assertFalse(obj._wl_copy_supports_sensitive())

        obj = _make_injector()
        with patch(
            "vocalinux.text_injection.text_injector.subprocess.run",
            side_effect=FileNotFoundError("wl-copy"),
        ):
            self.assertFalse(obj._wl_copy_supports_sensitive())


class TestBinaryClipboardSaveRestore(unittest.TestCase):
    """Tests for saving and restoring non-text (binary/image) clipboard payloads."""

    def test_select_binary_target_prefers_lossless_image_and_skips_meta_text_and_invalid(
        self,
    ) -> None:
        """Selects image/png ahead of other formats and rejects meta/text/non-MIME atoms."""
        from vocalinux.text_injection.text_injector import TextInjector

        self.assertEqual(
            TextInjector._select_binary_clipboard_target(
                [
                    "TARGETS",
                    "TIMESTAMP",
                    "MULTIPLE",
                    "SAVE_TARGETS",
                    "PIXMAP",
                    "UTF8_STRING",
                    "text/plain",
                    "text/plain;charset=utf-8",
                    "--malicious-flag",
                    "bad target",
                    "image/bmp",
                    "IMAGE/PNG",
                    "text/html",
                ]
            ),
            "IMAGE/PNG",
        )
        self.assertEqual(
            TextInjector._select_binary_clipboard_target(["text/uri-list", "image/x-custom"]),
            "image/x-custom",
        )
        self.assertEqual(
            TextInjector._select_binary_clipboard_target(["application/octet-stream", "text/html"]),
            "text/html",
        )
        self.assertIsNone(
            TextInjector._select_binary_clipboard_target(
                ["TARGETS", "TIMESTAMP", "PIXMAP", "UTF8_STRING", "text/plain"]
            )
        )

    def test_read_bounded_binary_output_reads_real_pipe_within_cap(self) -> None:
        """Reads multi-chunk binary payload from a real pipe up to the configured cap."""
        obj = _make_injector()
        read_fd, write_fd = os.pipe()
        payload = b"\x89PNG\r\n\x1a\n" + b"A" * 4096
        os.write(write_fd, payload)
        os.close(write_fd)

        fake_proc = MagicMock()
        fake_proc.stdout = os.fdopen(read_fd, "rb", buffering=0)
        fake_proc.wait.return_value = 0
        fake_proc.poll.return_value = 0

        with patch(
            "vocalinux.text_injection.text_injector.subprocess.Popen",
            return_value=fake_proc,
        ):
            result = obj._read_bounded_binary_output(
                ["xclip", "-selection", "clipboard", "-t", "image/png", "-o"],
                max_bytes=8192,
                timeout=1.0,
            )

        self.assertEqual(result, payload)
        fake_proc.kill.assert_not_called()

    def test_read_bounded_binary_output_aborts_and_kills_on_oversized_payload(self) -> None:
        """Payload larger than max_bytes returns None and kills the child process."""
        obj = _make_injector()
        read_fd, write_fd = os.pipe()
        os.write(write_fd, b"X" * 2048)
        os.close(write_fd)

        fake_proc = MagicMock()
        fake_proc.stdout = os.fdopen(read_fd, "rb", buffering=0)
        fake_proc.poll.return_value = None

        with patch(
            "vocalinux.text_injection.text_injector.subprocess.Popen",
            return_value=fake_proc,
        ):
            result = obj._read_bounded_binary_output(
                ["wl-paste", "--no-newline", "--type", "image/png"],
                max_bytes=1024,
                timeout=1.0,
            )

        self.assertIsNone(result)
        fake_proc.kill.assert_called_once_with()

    def test_read_bounded_binary_output_aborts_and_kills_on_timeout(self) -> None:
        """A stalled clipboard owner times out cleanly and kills the child process."""
        obj = _make_injector()
        read_fd, write_fd = os.pipe()
        fake_proc = MagicMock()
        fake_proc.stdout = os.fdopen(read_fd, "rb", buffering=0)
        fake_proc.poll.return_value = None

        try:
            with patch(
                "vocalinux.text_injection.text_injector.subprocess.Popen",
                return_value=fake_proc,
            ):
                result = obj._read_bounded_binary_output(
                    ["xclip", "-selection", "clipboard", "-t", "image/png", "-o"],
                    max_bytes=1024,
                    timeout=0.05,
                )
        finally:
            os.close(write_fd)

        self.assertIsNone(result)
        fake_proc.kill.assert_called_once_with()

    def test_read_bounded_binary_output_returns_none_on_nonzero_exit_or_empty(self) -> None:
        """Returns None when the reader exits non-zero or produces zero bytes."""
        import io

        obj = _make_injector()
        for data, returncode in ((b"partial", 1), (b"", 0)):
            fake_proc = MagicMock()
            fake_proc.stdout = io.BytesIO(data)
            fake_proc.wait.return_value = returncode
            fake_proc.poll.return_value = returncode
            with patch(
                "vocalinux.text_injection.text_injector.subprocess.Popen",
                return_value=fake_proc,
            ):
                result = obj._read_bounded_binary_output(
                    ["xclip", "-selection", "clipboard", "-t", "image/png", "-o"],
                    max_bytes=1024,
                    timeout=1.0,
                )
            self.assertIsNone(result)

    def test_read_binary_clipboard_uses_wl_paste_on_wayland(self) -> None:
        """Wayland binary clipboard read lists types via wl-paste and reads image/png."""
        from vocalinux.text_injection.text_injector import _BinaryClipboardContent

        obj = _make_injector()
        png_bytes = b"\x89PNGwayland"
        with (
            patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}),
            patch(
                "vocalinux.text_injection.text_injector.shutil.which",
                side_effect=lambda cmd: "/usr/bin/wl-paste" if cmd == "wl-paste" else None,
            ),
            patch(
                "vocalinux.text_injection.text_injector.subprocess.run",
                return_value=MagicMock(returncode=0, stdout="image/jpeg\nimage/png\n"),
            ) as mock_run,
            patch.object(
                obj, "_read_bounded_binary_output", return_value=png_bytes
            ) as mock_read_bin,
        ):
            result = obj._read_binary_clipboard(prefer_x11=False)

        self.assertEqual(result, _BinaryClipboardContent(mime_type="image/png", data=png_bytes))
        self.assertEqual(mock_run.call_args.args[0], ["wl-paste", "--list-types"])
        self.assertEqual(
            mock_read_bin.call_args.args[0],
            ["wl-paste", "--no-newline", "--type", "image/png"],
        )

    def test_write_binary_clipboard_supports_wl_copy_and_xclip_and_skips_xsel(self) -> None:
        """Binary restore supports wl-copy and xclip, skipping xsel and unhealthy tools."""
        from vocalinux.text_injection.text_injector import _BinaryClipboardContent

        content = _BinaryClipboardContent(mime_type="image/png", data=b"\x89PNGdata")

        obj = _make_injector()
        with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            self.assertTrue(obj._write_binary_clipboard(content, tools=["xsel", "wl-copy"]))
        self.assertEqual(mock_run.call_args.args[0], ["wl-copy", "--type", "image/png"])
        self.assertEqual(mock_run.call_args.kwargs.get("input"), b"\x89PNGdata")
        self.assertEqual(mock_run.call_args.kwargs.get("stdout"), subprocess.DEVNULL)
        self.assertEqual(mock_run.call_args.kwargs.get("stderr"), subprocess.DEVNULL)

        obj._clipboard_tool_health["wl-copy"] = False
        with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            self.assertTrue(obj._write_binary_clipboard(content, tools=["wl-copy", "xclip"]))
        self.assertEqual(
            mock_run.call_args.args[0],
            ["xclip", "-selection", "clipboard", "-i", "-t", "image/png"],
        )
        self.assertEqual(mock_run.call_args.kwargs.get("input"), b"\x89PNGdata")

        # When the only binary-capable writer was previously marked unhealthy by a
        # text-copy failure, restore still attempts it rather than dropping the image.
        obj._clipboard_tool_health["xclip"] = False
        with patch("vocalinux.text_injection.text_injector.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            self.assertTrue(obj._write_binary_clipboard(content, tools=["xclip", "xsel"]))
        self.assertEqual(
            mock_run.call_args.args[0],
            ["xclip", "-selection", "clipboard", "-i", "-t", "image/png"],
        )
        self.assertTrue(obj._clipboard_tool_health["xclip"])

    def test_wayland_ydotool_paste_saves_and_restores_image_clipboard(self) -> None:
        """Wayland ydotool paste saves and restores a binary image when text read returns None."""
        from vocalinux.text_injection.text_injector import _BinaryClipboardContent

        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        saved = _BinaryClipboardContent(mime_type="image/png", data=b"\x89PNGway")
        restored: list[Any] = []

        with (
            patch(
                "vocalinux.text_injection.text_injector.shutil.which",
                side_effect=lambda cmd: "/usr/bin/wl-copy" if cmd == "wl-copy" else None,
            ),
            patch.object(obj, "_read_clipboard", side_effect=[None, "привет"]),
            patch.object(obj, "_read_binary_clipboard", return_value=saved),
            patch.object(obj, "_copy_to_clipboard", return_value=True),
            patch.object(
                obj,
                "_write_binary_clipboard",
                side_effect=lambda content, tools=None: restored.append(content) or True,
            ),
            patch.object(obj, "_ydotool_ctrl_v_command", return_value=["ydotool", "key", "ctrl+v"]),
            patch.object(obj, "_should_copy_to_clipboard", return_value=False),
            patch(
                "vocalinux.text_injection.text_injector.subprocess.run",
                return_value=MagicMock(returncode=0),
            ),
            _joined_restore_workers(),
        ):
            self.assertTrue(obj._inject_via_clipboard_paste("привет"))

        self.assertEqual(restored, [saved])

    def test_wayland_paste_skips_overwrite_when_no_healthy_binary_writer_exists(self) -> None:
        """Saved binary clipboard is not overwritten when only xsel (non-binary) is usable."""
        from vocalinux.text_injection.text_injector import _BinaryClipboardContent

        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        saved = _BinaryClipboardContent(mime_type="image/png", data=b"\x89PNGway")

        with (
            patch(
                "vocalinux.text_injection.text_injector.shutil.which",
                side_effect=lambda cmd: "/usr/bin/xsel" if cmd == "xsel" else None,
            ),
            patch.object(obj, "_read_clipboard", return_value=None),
            patch.object(obj, "_read_binary_clipboard", return_value=saved),
            patch.object(obj, "_copy_to_clipboard") as mock_copy,
            patch.object(obj, "_should_copy_to_clipboard", return_value=False),
        ):
            self.assertFalse(obj._inject_via_clipboard_paste("привет"))

        mock_copy.assert_not_called()

    def test_wayland_image_restore_skipped_when_clipboard_changed_during_delay(self) -> None:
        """Binary restore is skipped if the user copied something else during the 300ms window."""
        from vocalinux.text_injection.text_injector import _BinaryClipboardContent

        obj = _make_injector()
        obj.wayland_tool = "ydotool"
        saved = _BinaryClipboardContent(mime_type="image/png", data=b"\x89PNGway")
        restored: list[Any] = []

        with (
            patch(
                "vocalinux.text_injection.text_injector.shutil.which",
                side_effect=lambda cmd: "/usr/bin/wl-copy" if cmd == "wl-copy" else None,
            ),
            patch.object(obj, "_read_clipboard", side_effect=[None, "user copied new text"]),
            patch.object(obj, "_read_binary_clipboard", return_value=saved),
            patch.object(obj, "_copy_to_clipboard", return_value=True),
            patch.object(
                obj,
                "_write_binary_clipboard",
                side_effect=lambda content, tools=None: restored.append(content) or True,
            ),
            patch.object(obj, "_ydotool_ctrl_v_command", return_value=["ydotool", "key", "ctrl+v"]),
            patch.object(obj, "_should_copy_to_clipboard", return_value=False),
            patch(
                "vocalinux.text_injection.text_injector.subprocess.run",
                return_value=MagicMock(returncode=0),
            ),
            _joined_restore_workers(),
        ):
            self.assertTrue(obj._inject_via_clipboard_paste("привет"))

        self.assertEqual(restored, [])


if __name__ == "__main__":
    unittest.main()
