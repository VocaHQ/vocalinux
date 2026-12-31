"""
System tray host detection for Vocalinux.

The tray icon is shown by an AppIndicator library. It registers a
StatusNotifierItem when an ``org.kde.StatusNotifierWatcher`` owns its name on
the session bus. The GTK 3 AppIndicator libraries (Ayatana and Canonical) fall
back to a ``GtkStatusIcon``, which embeds into an XEmbed system tray (Xfce,
LXDE, stalonetray, i3bar-style trays) when no watcher exists. The GTK-free
libayatana-appindicator-glib has no such fallback.

This module decides whether "no tray host" is real, so the startup warning and
dialog only appear when the icon really has nowhere to go.
"""

import ctypes
import logging
import os
import platform
from typing import Callable, Mapping, Optional

logger = logging.getLogger(__name__)

_XLIB_SONAME = "libX11.so.6"

# os-release ID (or an ID_LIKE entry) -> its package manager's install command.
_INSTALL_COMMANDS = {
    "debian": "sudo apt install",
    "ubuntu": "sudo apt install",
    "fedora": "sudo dnf install",
    "rhel": "sudo dnf install",
    "centos": "sudo dnf install",
    "arch": "sudo pacman -S",
}

# Package names per install command; the generic text is for unknown distros.
APPINDICATOR_EXTENSION = {
    "sudo apt install": "gnome-shell-extension-appindicator",
    "sudo dnf install": "gnome-shell-extension-appindicator",
    "sudo pacman -S": "gnome-shell-extension-appindicator",
    None: "Install gnome-shell-extension-appindicator with your package manager.",
}
APPINDICATOR_LIBRARY = {
    "sudo apt install": "gir1.2-ayatanaappindicator3-0.1",
    "sudo dnf install": "libayatana-appindicator-gtk3",
    "sudo pacman -S": "libayatana-appindicator",
    None: "Install the Ayatana AppIndicator GTK 3 library with your package manager.",
}


def install_hint(
    packages: Mapping[Optional[str], str], os_release: Optional[Mapping[str, str]] = None
) -> str:
    """Return this distro's install command for ``packages``, or its generic text.

    The distro comes from os-release ``ID`` then ``ID_LIKE``; ``os_release`` is for tests.
    """
    if os_release is None:
        try:
            os_release = platform.freedesktop_os_release()
        except OSError:
            os_release = {}
    ids = [os_release.get("ID", ""), *os_release.get("ID_LIKE", "").split()]
    command = next((_INSTALL_COMMANDS[i] for i in ids if i in _INSTALL_COMMANDS), None)
    if command is None:
        return packages[None]
    return f"{command} {packages[command]}"


def is_wayland_session(environ: Optional[Mapping[str, str]] = None) -> bool:
    """Return True when the desktop session is Wayland.

    A live Wayland socket wins over a stale ``XDG_SESSION_TYPE``. On Wayland the
    XEmbed check is skipped: a tray in XWayland is not what users see.
    """
    env = os.environ if environ is None else environ
    if env.get("XDG_SESSION_TYPE", "").lower() == "wayland":
        return True
    return bool(env.get("WAYLAND_DISPLAY"))


def has_xembed_tray(display_name: Optional[str] = None) -> bool:
    """Return True when an XEmbed system tray manager is running.

    The freedesktop System Tray spec has the tray manager own the X selection
    ``_NET_SYSTEM_TRAY_S<screen>``. This opens a short-lived Xlib connection
    and asks for that selection's owner. It does not create a tray icon.

    Returns False when there is no X display or the check fails, so callers
    fall back to warning.
    """
    name = display_name if display_name is not None else os.environ.get("DISPLAY")
    if not name:
        return False

    try:
        xlib = ctypes.CDLL(_XLIB_SONAME)
    except OSError as e:
        logger.debug(f"Cannot load {_XLIB_SONAME} for XEmbed tray check: {e}")
        return False

    try:
        xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        xlib.XOpenDisplay.restype = ctypes.c_void_p
        xlib.XDefaultScreen.argtypes = [ctypes.c_void_p]
        xlib.XDefaultScreen.restype = ctypes.c_int
        xlib.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        xlib.XInternAtom.restype = ctypes.c_ulong
        xlib.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        xlib.XGetSelectionOwner.restype = ctypes.c_ulong
        xlib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        xlib.XCloseDisplay.restype = ctypes.c_int

        display = xlib.XOpenDisplay(name.encode())
        if not display:
            logger.debug(f"Cannot open X display {name!r} for XEmbed tray check")
            return False
        try:
            screen = xlib.XDefaultScreen(display)
            selection = f"_NET_SYSTEM_TRAY_S{screen}".encode()
            # only_if_exists=True: an atom nobody interned has no owner.
            atom = xlib.XInternAtom(display, selection, 1)
            if not atom:
                return False
            return bool(xlib.XGetSelectionOwner(display, atom))
        finally:
            xlib.XCloseDisplay(display)
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError) as e:
        logger.debug(f"XEmbed tray check failed: {e}")
        return False


def tray_host_missing(
    sni_watcher_present: bool,
    *,
    xembed_fallback: bool,
    wayland: bool,
    xembed_tray_present: Callable[[], bool],
) -> bool:
    """Decide whether to warn that the tray icon has no host.

    Args:
        sni_watcher_present: A StatusNotifierWatcher is on the session bus.
        xembed_fallback: The AppIndicator backend falls back to XEmbed.
        wayland: The session is Wayland (only the watcher counts there).
        xembed_tray_present: Probe for an XEmbed tray manager. Called only
            when its answer matters.

    Returns:
        True when neither host can show the icon.
    """
    if sni_watcher_present:
        return False
    if wayland or not xembed_fallback:
        return True
    return not xembed_tray_present()
