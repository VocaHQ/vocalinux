"""A fake X11 desktop for focused-window tests: xdotool plus the libxcb calls we make."""

import contextlib
import ctypes
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Optional
from unittest.mock import MagicMock, patch

_MODULE = "vocalinux.text_injection.focused_window"


@dataclass
class FakeWindow:
    """An X11 window; ``wm_class`` holds the raw property bytes, None when unset."""

    wm_class: Optional[bytes] = None
    title: str = ""
    pid: str = ""
    wm_class_format: int = 8


@dataclass
class FakeX11:
    """Windows by id, plus the ids that successive ``getactivewindow`` calls report."""

    windows: dict[str, FakeWindow]
    active: list[str]
    connected: bool = True
    commands: list[tuple[str, ...]] = field(default_factory=list)

    def run(self, cmd: list[str], **_kwargs: object) -> MagicMock:
        """Stand in for ``subprocess.run``; classname and xprop calls are failures."""
        self.commands.append(tuple(cmd))
        if cmd[1] == "getactivewindow":
            stdout = self.active.pop(0) if len(self.active) > 1 else self.active[0]
        elif cmd[1] == "getwindowname":
            stdout = self.windows.get(cmd[2], FakeWindow()).title
        elif cmd[1] == "getwindowpid":
            stdout = self.windows.get(cmd[2], FakeWindow()).pid
        else:
            raise AssertionError(f"unexpected command: {cmd}")
        return MagicMock(returncode=0 if stdout else 1, stdout=stdout)

    def xcb(self) -> MagicMock:
        """Return a libxcb double that serves WM_CLASS from real ctypes buffers."""
        xcb = MagicMock()
        buffers: dict[int, tuple[ctypes.Array, bytes]] = {}
        xcb.xcb_connect.return_value = 0x1234
        xcb.xcb_connection_has_error.return_value = 0 if self.connected else 1
        xcb.xcb_get_property.side_effect = lambda *args: args[2]

        def reply(_connection: int, window_id: int, _error: None) -> Optional[int]:
            window = self.windows.get(str(window_id))
            if window is None:  # BadWindow
                return None
            fmt = 0 if window.wm_class is None else window.wm_class_format
            buffer = ctypes.create_string_buffer(bytes([1, fmt]) + (window.wm_class or b""))
            address = ctypes.addressof(buffer)
            buffers[address] = (buffer, window.wm_class or b"")
            return address

        xcb.xcb_get_property_reply.side_effect = reply
        xcb.xcb_get_property_value.side_effect = lambda address: address + 2
        xcb.xcb_get_property_value_length.side_effect = lambda address: len(buffers[address][1])
        return xcb

    @contextlib.contextmanager
    def installed(self, tools: frozenset[str] = frozenset({"xdotool"})) -> Iterator[MagicMock]:
        """Patch the probe onto this desktop; yields the libxcb double."""
        xcb = self.xcb()
        with (
            patch(
                f"{_MODULE}.shutil.which",
                side_effect=lambda cmd: f"/usr/bin/{cmd}" if cmd in tools else None,
            ),
            patch(f"{_MODULE}.subprocess.run", side_effect=self.run),
            patch("ctypes.CDLL", return_value=xcb),
        ):
            yield xcb
