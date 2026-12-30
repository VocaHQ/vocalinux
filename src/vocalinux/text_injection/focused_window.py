"""
Focused-window identity for choosing a clipboard paste shortcut.

Clipboard injection uses Ctrl+V in ordinary text fields and Ctrl+Shift+V in
terminal emulators. This module identifies the focused window on X11 and on
common Wayland compositors so injection can pick the right chord.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

from ..utils.host_process import host_env

logger = logging.getLogger(__name__)

_PROBE_TIMEOUT = 1.0
_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")

# Exact app-id / WM_CLASS / process basename tokens. Keep these specific so
# editors with a "Terminal" panel or a file named terminal.py are not treated
# as terminal emulators.
TERMINAL_APP_TOKENS: frozenset[str] = frozenset(
    {
        "alacritty",
        "blackbox",
        "console",
        "contour",
        "coolretroterm",
        "deepinterminal",
        "electerm",
        "eterm",
        "foot",
        "footclient",
        "ghostty",
        "gnometerminal",
        "gnometerminalserver",
        "guake",
        "hyper",
        "kgx",
        "kitty",
        "konsole",
        "lxterminal",
        "mateterminal",
        "ptyxis",
        "qterminal",
        "rio",
        "rxvt",
        "rxvtunicode",
        "sakura",
        "st",
        "stterm",
        "tabby",
        "terminator",
        "terminology",
        "tilix",
        "tilda",
        "urxvt",
        "uxterm",
        "warp",
        "wezterm",
        "weztermgui",
        "xfce4terminal",
        "xterm",
        "yakuake",
    }
)

# Broader class/app-id fragments that still mean "this is a terminal app".
# Applied only to app_id / wm_class / process name, never to the window title.
_TERMINAL_IDENTITY_HINTS: tuple[str, ...] = (
    "terminal",
    "konsole",
    "alacritty",
    "wezterm",
    "ghostty",
    "kitty",
)

# IDEs and editors whose window title often contains "Terminal" for a nested
# panel. Auto-detect must not treat those as standalone terminal emulators.
_NESTED_TERMINAL_HOSTS: frozenset[str] = frozenset(
    {
        "atom",
        "code",
        "codeoss",
        "codium",
        "cursor",
        "gnomebuilder",
        "jetbrains",
        "sublime",
        "sublimetext",
        "vscodium",
        "zed",
        "zededitor",
    }
)


@dataclass(frozen=True)
class FocusedWindow:
    """Identity of the currently focused window, when it can be determined."""

    app_id: str = ""
    wm_class: str = ""
    title: str = ""
    process_name: str = ""
    # X11 WM_CLASS instance name: free text a user can set (xterm -name code).
    wm_instance: str = ""

    def identity_blob(self) -> str:
        """Return a lowercase blob of app identity fields, excluding the title."""
        parts = [
            part
            for part in (self.app_id, self.wm_instance, self.wm_class, self.process_name)
            if isinstance(part, str) and part
        ]
        return " ".join(parts).lower()


def _normalize_token(value: str) -> str:
    """Collapse a class, app-id, or process name to an alphanumeric token."""
    if not isinstance(value, str):
        return ""
    return _TOKEN_SPLIT.sub("", value.lower())


def _identity_tokens(window: FocusedWindow) -> set[str]:
    """Return normalized tokens from app identity fields."""
    tokens: set[str] = set()
    for raw in (window.app_id, window.wm_class, window.process_name):
        if not isinstance(raw, str) or not raw:
            continue
        lowered = raw.lower()
        tokens.add(_normalize_token(lowered))
        tokens.update(part for part in _TOKEN_SPLIT.split(lowered) if part)
        # org.gnome.Terminal -> also keep the last dotted component.
        if "." in lowered:
            tokens.add(_normalize_token(lowered.rsplit(".", 1)[-1]))
    tokens.discard("")
    return tokens


def _names_terminal(window: FocusedWindow) -> bool:
    """Return True when app id, class or process names a terminal and none names an IDE."""
    tokens = _identity_tokens(window)
    if tokens & _NESTED_TERMINAL_HOSTS:
        return False
    if tokens & TERMINAL_APP_TOKENS:
        return True
    fields = (window.app_id, window.wm_class, window.process_name)
    identity = " ".join(field for field in fields if isinstance(field, str)).lower()
    return any(hint in identity for hint in _TERMINAL_IDENTITY_HINTS)


def looks_like_terminal(window: FocusedWindow) -> bool:
    """Return True when the window identity is a standalone terminal emulator.

    Nested terminal panels inside IDEs are left to the Settings override,
    because window title matching is too noisy (``terminal.py``, "Terminal"
    sidebars, and similar).

    On X11 the class names the application, while the instance is free text
    (``xterm -name code``, a browser's site name). The instance only counts when
    nothing else names a terminal or an IDE, and only as an exact terminal name,
    so ``xterm -class WorkProfile`` is still a terminal.
    """
    if _names_terminal(window):
        return True
    if not window.wm_instance or _identity_tokens(window) & _NESTED_TERMINAL_HOSTS:
        return False
    # Compared as written: normalizing would turn a site name like "tab.by" into "tabby".
    return window.wm_instance.lower() in TERMINAL_APP_TOKENS


def _run_text(cmd: list[str], env: Optional[dict[str, str]] = None) -> str:
    """Run a short command and return stripped stdout, or empty on failure."""
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=_PROBE_TIMEOUT,
            check=False,
            env=host_env(env),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode != 0:
        return ""
    stdout = result.stdout
    if not isinstance(stdout, str):
        return ""
    return stdout.strip()


def _process_name_for_pid(pid: str) -> str:
    """Read ``/proc/<pid>/comm`` when the pid looks numeric."""
    if not isinstance(pid, str) or not pid.isdigit():
        return ""
    try:
        with open(f"/proc/{pid}/comm", "r", encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def _x11_probe_env() -> dict[str, str]:
    """Return an env mapping that can talk to X11 or XWayland."""
    env = os.environ.copy()
    if not env.get("DISPLAY"):
        env["DISPLAY"] = ":0"
    return env


class _XcbCookie(ctypes.Structure):
    """``xcb_get_property_cookie_t``, which libxcb passes by value."""

    _fields_ = [("sequence", ctypes.c_uint)]


_XA_WM_CLASS = 67
# One libxcb read at a time: a frozen server then holds one blocked thread, not one per probe.
_WM_CLASS_READ = threading.Semaphore(1)
_XCB_ANY_PROPERTY_TYPE = 0


def _query_wm_class(window_id: int, display_name: str) -> tuple[str, str]:
    """Read WM_CLASS over a short-lived libxcb connection.

    libxcb rather than Xlib: Xlib's default handler exits the whole process
    when the window has vanished (BadWindow); here that is only a NULL reply.
    """
    xcb = ctypes.CDLL("libxcb.so.1")
    xcb.xcb_connect.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
    xcb.xcb_connect.restype = ctypes.c_void_p
    xcb.xcb_connection_has_error.argtypes = [ctypes.c_void_p]
    xcb.xcb_get_property.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint8,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
    ]
    xcb.xcb_get_property.restype = _XcbCookie
    xcb.xcb_get_property_reply.argtypes = [ctypes.c_void_p, _XcbCookie, ctypes.c_void_p]
    xcb.xcb_get_property_reply.restype = ctypes.c_void_p
    xcb.xcb_get_property_value.argtypes = [ctypes.c_void_p]
    xcb.xcb_get_property_value.restype = ctypes.c_void_p
    xcb.xcb_get_property_value_length.argtypes = [ctypes.c_void_p]
    xcb.xcb_disconnect.argtypes = [ctypes.c_void_p]
    xcb.xcb_disconnect.restype = None
    libc = ctypes.CDLL(None)
    libc.free.argtypes = [ctypes.c_void_p]
    libc.free.restype = None

    # Never NULL: a failed connection is an object in an error state.
    connection = xcb.xcb_connect(os.fsencode(display_name), None)
    try:
        if xcb.xcb_connection_has_error(connection):
            logger.debug("Cannot open X display %r to read WM_CLASS", display_name)
            return "", ""
        # 256 four-byte units: far more than any real class, and one atomic read.
        cookie = xcb.xcb_get_property(
            connection, 0, window_id, _XA_WM_CLASS, _XCB_ANY_PROPERTY_TYPE, 0, 256
        )
        reply = xcb.xcb_get_property_reply(connection, cookie, None)
        if not reply:
            return "", ""
        try:
            # The reply's second byte is the property format: 8 for text, 0 when unset.
            if ctypes.string_at(reply, 2)[1] != 8:
                return "", ""
            value = ctypes.string_at(
                xcb.xcb_get_property_value(reply), xcb.xcb_get_property_value_length(reply)
            )
        finally:
            libc.free(reply)
    finally:
        xcb.xcb_disconnect(connection)
    # Escape non-ASCII bytes, as xprop does: token matching splits on accented
    # letters, which would find the terminal "rio" in "cenário".
    instance, _, rest = value.decode("ascii", "backslashreplace").partition("\0")
    return instance, rest.partition("\0")[0]


def read_wm_class(window_id: str) -> tuple[str, str]:
    """Return an X11 window's WM_CLASS as (instance, class), empty when it has none.

    ``xdotool getwindowclassname`` must not be used for this. Before xdotool
    4.20251130.1 it frees an uninitialized ``XClassHint`` when the window has
    no WM_CLASS and dies with SIGABRT; later versions print a literal "(null)".
    KDE Plasma on Wayland has such a window active whenever a native Wayland
    client holds focus: KWin's property-less XWayland placeholder.

    libxcb waits for the server without a timeout, so the read runs on its own
    daemon thread, and only one runs at a time: a server frozen in mid-read
    costs that one thread, and later reads give up after the same timeout.
    """
    if not window_id.isdigit():
        return "", ""
    deadline = time.monotonic() + _PROBE_TIMEOUT
    if not _WM_CLASS_READ.acquire(timeout=_PROBE_TIMEOUT):
        logger.debug("An earlier WM_CLASS read is still blocked; skipping window %s", window_id)
        return "", ""
    display_name = _x11_probe_env()["DISPLAY"]
    result: queue.Queue[tuple[str, str]] = queue.Queue(maxsize=1)

    def read() -> None:
        try:
            result.put(_query_wm_class(int(window_id), display_name))
        except (AttributeError, OSError) as exc:
            logger.debug("Cannot read WM_CLASS with libxcb: %s", exc)
            result.put(("", ""))
        finally:
            _WM_CLASS_READ.release()

    try:
        threading.Thread(target=read, daemon=True, name="vocalinux-wm-class").start()
    except RuntimeError as exc:
        _WM_CLASS_READ.release()
        logger.debug("Cannot start the WM_CLASS reader: %s", exc)
        return "", ""
    try:
        return result.get(timeout=max(deadline - time.monotonic(), 0))
    except queue.Empty:
        logger.debug("Timed out reading WM_CLASS of window %s", window_id)
        return "", ""


def _focused_window_x11() -> Optional[FocusedWindow]:
    """Identify the active X11 / XWayland window via xdotool and libxcb."""
    if not shutil.which("xdotool"):
        return None
    env = _x11_probe_env()
    window_id = _run_text(["xdotool", "getactivewindow"], env)
    if not window_id:
        return None
    title = _run_text(["xdotool", "getwindowname", window_id], env)
    pid = _run_text(["xdotool", "getwindowpid", window_id], env)
    wm_instance, wm_class = read_wm_class(window_id)
    return FocusedWindow(
        wm_class=wm_class,
        wm_instance=wm_instance,
        title=title,
        process_name=_process_name_for_pid(pid),
    )


def _read_process_environ(pid: str) -> Optional[dict[str, str]]:
    """Return ``/proc/<pid>/environ`` as a dict, or None when it cannot be read."""
    if not pid.isdigit():
        return None
    try:
        with open(f"/proc/{pid}/environ", "rb") as handle:
            raw = handle.read()
    except OSError:
        return None
    environ: dict[str, str] = {}
    for entry in raw.split(b"\0"):
        key, sep, value = entry.partition(b"=")
        if sep:
            environ[key.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
    return environ


# Shared libraries that identify the toolkit an X11 client draws its text fields with.
_GTK_LIBRARY_MARKERS = ("libgtk-3.so", "libgtk-x11-2.0.so", "libgtk-4.so")
_QT_LIBRARY_MARKERS = ("libQt5Gui.so", "libQt6Gui.so", "libQtGui.so")
_IM_MODULE_VARIABLES = {"gtk": "GTK_IM_MODULE", "qt": "QT_IM_MODULE"}


def _process_toolkits(pid: str) -> set[str]:
    """Return the GUI toolkits (``gtk``, ``qt``) mapped into a process, if readable."""
    if not pid.isdigit():
        return set()
    try:
        with open(f"/proc/{pid}/maps", "r", encoding="utf-8", errors="replace") as handle:
            maps = handle.read()
    except OSError:
        return set()
    toolkits: set[str] = set()
    if any(marker in maps for marker in _GTK_LIBRARY_MARKERS):
        toolkits.add("gtk")
    if any(marker in maps for marker in _QT_LIBRARY_MARKERS):
        toolkits.add("qt")
    return toolkits


def _toolkit_uses_ibus(environ: dict[str, str], toolkit: str) -> bool:
    """True when a GTK or Qt client with this environment loads the IBus module.

    The toolkit's own variable decides. ``xim`` hands the choice to XIM, which
    reaches IBus only through ``XMODIFIERS=@im=ibus``.
    """
    module = environ.get(_IM_MODULE_VARIABLES[toolkit], "").strip().lower()
    if module == "xim":
        return "@im=ibus" in environ.get("XMODIFIERS", "").lower()
    return "ibus" in module


def environ_uses_ibus_im(environ: dict[str, str], toolkits: frozenset[str] = frozenset()) -> bool:
    """True when a client with this environment and these toolkits talks to IBus.

    For a known GTK or Qt client only that toolkit's variable counts, so an
    IBus setting meant for the other toolkit does not hide a missing one. When
    the toolkit is unknown (plain Xlib, Tk, Motif or a custom toolkit), every
    input method variable that is set must select IBus, and at least one must.
    """
    known = toolkits & _IM_MODULE_VARIABLES.keys()
    if known:
        return all(_toolkit_uses_ibus(environ, toolkit) for toolkit in known)
    values = [
        environ.get(name, "").strip().lower()
        for name in ("GTK_IM_MODULE", "QT_IM_MODULE", "XMODIFIERS")
    ]
    selected = [value for value in values if value]
    return bool(selected) and all("ibus" in value for value in selected)


def focused_xwayland_client_without_ibus() -> bool:
    """True when a Wayland session has an XWayland client focused that IBus cannot reach.

    An X11 client only talks to IBus through an input method module that it
    loads at startup from GTK_IM_MODULE (GTK), QT_IM_MODULE (Qt) or XMODIFIERS
    (XIM). Its toolkit is read from the libraries it has mapped. Without
    one, IBus has no input context for it: the Vocalinux engine still commits
    and reports success, and the text goes nowhere (#972). The client's own
    environment is read because it can differ from the one Vocalinux runs in.

    While a native Wayland client holds focus, XWayland's active window is
    unset or a placeholder with no pid and no WM_CLASS, so this returns False.
    A real client whose environment cannot be read counts as not connected,
    since xdotool reaches every XWayland client and IBus does not.
    """
    if not os.environ.get("WAYLAND_DISPLAY") or not os.environ.get("DISPLAY"):
        return False
    if not shutil.which("xdotool"):
        return False
    env = _x11_probe_env()
    window_id = _run_text(["xdotool", "getactivewindow"], env)
    if not window_id:
        return False
    pid = _run_text(["xdotool", "getwindowpid", window_id], env)
    if not pid.isdigit():
        if not any(read_wm_class(window_id)):
            return False
        logger.debug("Focused XWayland window %s has no pid; assuming no IBus", window_id)
        return True
    environ = _read_process_environ(pid)
    if environ is None:
        logger.debug("Cannot read the environment of XWayland pid %s; assuming no IBus", pid)
        return True
    if environ_uses_ibus_im(environ, frozenset(_process_toolkits(pid))):
        return False
    logger.debug(
        "Focused XWayland client %s (pid %s) has no IBus input method module",
        _process_name_for_pid(pid) or window_id,
        pid,
    )
    return True


def _first_string(payload: dict[str, Any], *keys: str) -> str:
    """Return the first non-empty string value for the given keys."""
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _pid_from_payload(payload: dict[str, Any]) -> str:
    """Return a pid string from common compositor JSON fields."""
    value = payload.get("pid")
    if isinstance(value, int) and value > 0:
        return str(value)
    if isinstance(value, str) and value.isdigit():
        return value
    return ""


def _focused_from_json_object(payload: dict[str, Any]) -> FocusedWindow:
    """Build a FocusedWindow from a compositor JSON object."""
    wm_class = _first_string(payload, "class", "app_id")
    wm_instance = ""
    window_properties = payload.get("window_properties")
    if isinstance(window_properties, dict):
        # Sway's XWayland windows: the same WM_CLASS pair the X11 probe reads.
        wm_class = wm_class or _first_string(window_properties, "class")
        # Unstripped, so it compares the same as the X11 reader's value.
        instance = window_properties.get("instance")
        wm_instance = instance if isinstance(instance, str) else ""
    pid = _pid_from_payload(payload)
    return FocusedWindow(
        app_id=_first_string(payload, "app_id", "class"),
        wm_class=wm_class,
        wm_instance=wm_instance,
        title=_first_string(payload, "title", "name"),
        process_name=_process_name_for_pid(pid),
    )


def _find_focused_sway_node(node: Any) -> Optional[dict[str, Any]]:
    """Walk a Sway/i3 tree and return the focused container."""
    if not isinstance(node, dict):
        return None
    if node.get("focused"):
        return node
    for key in ("nodes", "floating_nodes"):
        children = node.get(key)
        if not isinstance(children, list):
            continue
        for child in children:
            found = _find_focused_sway_node(child)
            if found is not None:
                return found
    return None


def _load_json_command(cmd: list[str]) -> Any:
    """Run a command that prints JSON, or return None."""
    if not shutil.which(cmd[0]):
        return None
    raw = _run_text(cmd)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        logger.debug("Could not parse JSON from %s", cmd[0])
        return None


def _focused_window_wayland() -> Optional[FocusedWindow]:
    """Identify the focused window on Hyprland, Sway, or niri."""
    hypr = _load_json_command(["hyprctl", "activewindow", "-j"])
    if isinstance(hypr, dict) and hypr:
        return _focused_from_json_object(hypr)

    niri = _load_json_command(["niri", "msg", "-j", "focused-window"])
    if isinstance(niri, dict) and niri:
        return _focused_from_json_object(niri)

    sway_tree = _load_json_command(["swaymsg", "-t", "get_tree"])
    if sway_tree is None:
        sway_tree = _load_json_command(["i3-msg", "-t", "get_tree"])
    if isinstance(sway_tree, dict):
        focused = _find_focused_sway_node(sway_tree)
        if focused is not None:
            return _focused_from_json_object(focused)
    return None


def get_focused_window() -> Optional[FocusedWindow]:
    """Return focused-window identity, or None when it cannot be determined."""
    try:
        if os.environ.get("WAYLAND_DISPLAY"):
            wayland = _focused_window_wayland()
            if wayland is not None:
                return wayland
        return _focused_window_x11()
    except Exception as exc:
        logger.debug("Focused window probe failed: %s", exc)
        return None


def is_focused_window_terminal() -> bool:
    """Return True when the focused window looks like a terminal emulator."""
    window = get_focused_window()
    if window is None:
        return False
    is_terminal = looks_like_terminal(window)
    if is_terminal:
        logger.debug(
            "Focused window looks like a terminal: app_id=%r class=%r process=%r",
            window.app_id,
            window.wm_class,
            window.process_name,
        )
    return is_terminal
