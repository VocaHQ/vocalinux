"""
Focused-window identity for choosing a clipboard paste shortcut.

Clipboard injection uses Ctrl+V in ordinary text fields and Ctrl+Shift+V in
terminal emulators. This module identifies the focused window on X11 and on
common Wayland compositors so injection can pick the right chord.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, replace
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
    window_id: str = ""

    def identity_blob(self) -> str:
        """Return a lowercase blob of app identity fields, excluding the title."""
        parts = [
            part
            for part in (self.app_id, self.wm_class, self.process_name)
            if isinstance(part, str) and part
        ]
        return " ".join(parts).lower()

    def log_identifier(self) -> str:
        """Return a title-free identifier for logs."""
        parts = []
        if self.app_id:
            parts.append(f"app_id={self.app_id}")
        if self.wm_class:
            parts.append(f"class={self.wm_class}")
        if self.process_name:
            parts.append(f"process={self.process_name}")
        if self.window_id:
            parts.append(f"window_id={self.window_id}")
        return " ".join(parts) or "unknown"


def focus_changed(before: FocusedWindow, after: FocusedWindow) -> bool:
    """Return True when two probes identify different focused windows.

    When both probes carry an X11 window id, different ids mean a different
    window even with matching class, process, and title, while a title change
    in the same window is not a focus change. When either id is unknown, compare
    app identity fields and the title so a switch between windows of the same
    app still counts.
    """
    if before.window_id and after.window_id:
        return before.window_id != after.window_id
    return (before.app_id, before.wm_class, before.process_name, before.title) != (
        after.app_id,
        after.wm_class,
        after.process_name,
        after.title,
    )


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


def looks_like_terminal(window: FocusedWindow) -> bool:
    """Return True when the window identity is a standalone terminal emulator.

    Nested terminal panels inside IDEs are left to the Settings override,
    because window title matching is too noisy (``terminal.py``, "Terminal"
    sidebars, and similar).
    """
    tokens = _identity_tokens(window)
    if tokens & _NESTED_TERMINAL_HOSTS:
        return False
    if tokens & TERMINAL_APP_TOKENS:
        return True
    identity = window.identity_blob()
    return any(hint in identity for hint in _TERMINAL_IDENTITY_HINTS)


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


def read_wm_class(
    window_id: str,
    env: Optional[dict[str, str]] = None,
    *,
    xdotool_fallback: bool = False,
) -> str:
    """Return an X11 window's WM_CLASS without tripping xdotool's abort.

    ``xdotool getwindowclassname`` hands an uninitialized ``XClassHint`` to
    ``XFree`` when the window carries no WM_CLASS, so the process dies with
    SIGABRT ("free(): invalid size") and leaves a coredump behind. KDE Plasma
    on Wayland hits that on every probe: while a native Wayland client holds
    focus, KWin points XWayland's _NET_ACTIVE_WINDOW at a property-less window
    that ``xdotool getactivewindow`` still reports as the active window.

    ``xprop`` reads the property safely, so it is the primary source. When
    xprop is missing and ``xdotool_fallback`` is true, xdotool is used even
    for class-only clients (no title, no pid). A property-less placeholder
    may then abort the child; ``_run_text`` swallows that failure.
    """
    if not window_id:
        return ""
    if env is None:
        env = _x11_probe_env()
    if shutil.which("xprop"):
        xprop = _run_text(["xprop", "-id", window_id, "WM_CLASS"], env)
        return " ".join(re.findall(r'"([^"]+)"', xprop))
    if xdotool_fallback and shutil.which("xdotool"):
        return _run_text(["xdotool", "getwindowclassname", window_id], env)
    return ""


def _focused_window_x11() -> Optional[FocusedWindow]:
    """Identify the active X11 / XWayland window via xdotool."""
    if not shutil.which("xdotool"):
        return None
    env = _x11_probe_env()
    window_id = _run_text(["xdotool", "getactivewindow"], env)
    if not window_id:
        return None
    title = _run_text(["xdotool", "getwindowname", window_id], env)
    pid = _run_text(["xdotool", "getwindowpid", window_id], env)
    wm_class = read_wm_class(window_id, env, xdotool_fallback=True)
    return FocusedWindow(
        wm_class=wm_class,
        title=title,
        process_name=_process_name_for_pid(pid),
        window_id=window_id,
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
        if not read_wm_class(window_id, env):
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


def _window_id_from_payload(payload: dict[str, Any]) -> str:
    """Return an X11 window id from fields compositor JSON may expose."""
    for key in ("window_id", "window"):
        value = payload.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int) and value > 0:
            return str(value)
        if isinstance(value, str):
            stripped = value.strip()
            if stripped and stripped not in ("0", "null"):
                return stripped
    return ""


def _focused_from_json_object(payload: dict[str, Any]) -> FocusedWindow:
    """Build a FocusedWindow from a compositor JSON object."""
    wm_class = _first_string(payload, "class", "app_id")
    window_properties = payload.get("window_properties")
    if isinstance(window_properties, dict):
        wm_class = wm_class or _first_string(window_properties, "class", "instance")
    pid = _pid_from_payload(payload)
    return FocusedWindow(
        app_id=_first_string(payload, "app_id", "class"),
        wm_class=wm_class,
        title=_first_string(payload, "title", "name"),
        process_name=_process_name_for_pid(pid),
        window_id=_window_id_from_payload(payload),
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


def _x11_active_window_id() -> str:
    """Read the active X11 window id when xdotool can provide it."""
    if not shutil.which("xdotool"):
        return ""
    return _run_text(["xdotool", "getactivewindow"], _x11_probe_env())


def _has_window_identity(window: FocusedWindow) -> bool:
    """Return True when compositor JSON supplied fields to identify the window."""
    return bool(
        window.app_id or window.wm_class or window.title or window.process_name or window.window_id
    )


def get_focused_window() -> Optional[FocusedWindow]:
    """Return focused-window identity, or None when it cannot be determined."""
    try:
        if os.environ.get("WAYLAND_DISPLAY"):
            wayland = _focused_window_wayland()
            if wayland is not None:
                if not _has_window_identity(wayland):
                    window_id = _x11_active_window_id()
                    if window_id:
                        wayland = replace(wayland, window_id=window_id)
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
