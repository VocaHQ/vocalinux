"""
Keycode plans for typing text through the RemoteDesktop portal on Plasma Wayland.

``NotifyKeyboardKeysym`` leaves the modifier a character needs to KWin, which
sets it in its xkb state only around that one key. With an input method holding
the keyboard grab (Fedora KDE enables plasma-keyboard by default) the method
sees the key before the modifier, so ``A`` arrives as ``a``, AltGr characters
are lost, and the echoed modifier state leaves Shift logically held.

Pressing real modifier keys around the character's keycode, with a short pause
after each modifier edge (``remote_desktop_portal._MODIFIER_SETTLE_S``), makes
that much rarer on the configurations tested. It does not synchronize with the
input method, which still echoes modifier state asynchronously, and it does not
confirm that the text arrived. The key and modifiers come from the compositor's
own keymap as GTK received it on the Wayland socket, which also works inside a
Flatpak. Every entry is read back through ``translate_keyboard_state``; a
character with no verified position gets no step and keeps the keysym path.
"""

import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .remote_desktop_portal import char_to_keysym

logger = logging.getLogger(__name__)

# One character: (evdev keycode, evdev keycodes of the modifiers to hold).
KeyStep = Tuple[int, Tuple[int, ...]]

# GdkModifierType bits; Level3 (AltGr) is Mod5 in every stock xkb keymap.
SHIFT_MASK = 1 << 0
LEVEL3_MASK = 1 << 7

_XKB_EVDEV_OFFSET = 8
_XKB_KEYCODES = range(8, 256)
_XKB_MAX_GROUPS = 4

_KEYSYM_SHIFTS = (0xFFE1, 0xFFE2)  # Shift_L, Shift_R
_KEYSYM_LEVEL3 = 0xFE03  # ISO_Level3_Shift
_KEYSYM_RETURN = 0xFF0D
_KEYSYM_TAB = 0xFF09
_PREFERRED_SHIFT = 42  # KEY_LEFTSHIFT
_PREFERRED_LEVEL3 = 100  # KEY_RIGHTALT, only when the keymap makes it Level3


@dataclass(frozen=True)
class KeymapSnapshot:
    """Immutable character table per xkb group, built on the GTK thread."""

    groups: Tuple[Mapping[str, KeyStep], ...]
    shift: Optional[int]
    level3: Optional[int]


Translate = Callable[[int, int, int], Optional[Tuple[int, int]]]


def _char_for_keyval(keyval: int, keyval_to_unicode: Callable[[int], int]) -> Optional[str]:
    """The character a keyval types, keeping ``char_to_keysym``'s contract."""
    if keyval == _KEYSYM_RETURN:
        return "\n"
    if keyval == _KEYSYM_TAB:
        return "\t"
    # Dead keys and the keypad type differently per application; never plan them.
    if 0xFE50 <= keyval <= 0xFE93 or 0xFF80 <= keyval <= 0xFFBD:
        return None
    codepoint = keyval_to_unicode(keyval)
    if not codepoint:
        return None
    char = chr(codepoint)
    if char in "\n\t" or char_to_keysym(char) is None:
        return None
    return char


def _modifier_key(
    translate: Translate, group_count: int, keyvals: Sequence[int], preferred: int
) -> Optional[int]:
    """Evdev key that produces one of ``keyvals`` unmodified in every group."""
    found = [
        keycode - _XKB_EVDEV_OFFSET
        for keycode in _XKB_KEYCODES
        if all(
            (result := translate(keycode, 0, group)) is not None and result[0] in keyvals
            for group in range(group_count)
        )
    ]
    if preferred in found:
        return preferred
    return found[0] if found else None


def build_snapshot(
    translate: Translate, keyval_to_unicode: Callable[[int], int]
) -> Optional[KeymapSnapshot]:
    """Build the character table from ``translate(xkb_keycode, state, group)``.

    ``translate`` returns ``(keyval, effective_group)`` or None, like
    ``Gdk.Keymap.translate_keyboard_state``. A group exists when some key
    reports it as its effective group. The fewest modifiers win, then the
    lowest keycode.
    """
    group_count = 0
    for group in range(_XKB_MAX_GROUPS):
        if any(
            (result := translate(keycode, 0, group)) is not None and result[1] == group
            for keycode in _XKB_KEYCODES
        ):
            group_count = group + 1
    if group_count == 0:
        return None

    shift = _modifier_key(translate, group_count, _KEYSYM_SHIFTS, _PREFERRED_SHIFT)
    level3 = _modifier_key(translate, group_count, (_KEYSYM_LEVEL3,), _PREFERRED_LEVEL3)
    # shortcut: no Lock bit, so Caps Lock left on in KWin inverts planned letters;
    # upgrade if the portal ever exposes the compositor's lock state.
    states: List[Tuple[int, Tuple[int, ...]]] = [(0, ())]
    if shift is not None:
        states.append((SHIFT_MASK, (shift,)))
    if level3 is not None:
        states.append((LEVEL3_MASK, (level3,)))
    if shift is not None and level3 is not None:
        states.append((SHIFT_MASK | LEVEL3_MASK, (shift, level3)))

    groups: List[Dict[str, KeyStep]] = []
    for group in range(group_count):
        table: Dict[str, KeyStep] = {}
        for state, modifiers in states:
            for keycode in _XKB_KEYCODES:
                result = translate(keycode, state, group)
                if result is None:
                    continue
                char = _char_for_keyval(result[0], keyval_to_unicode)
                if char is not None and char not in table:
                    table[char] = (keycode - _XKB_EVDEV_OFFSET, modifiers)
        groups.append(table)
    return KeymapSnapshot(groups=tuple(groups), shift=shift, level3=level3)


def plan_text(snapshot: KeymapSnapshot, text: str, group: Optional[int]) -> List[Optional[KeyStep]]:
    """One step per character of ``text``; None keeps that character's keysym.

    A ``group`` inside the snapshot's range selects that group. Without one,
    a multi-group keymap only plans characters that take the same key and
    modifiers in every group, because the active group is unknown.
    """
    tables = snapshot.groups
    if group is not None and 0 <= group < len(tables):
        tables = (tables[group],)
    steps: List[Optional[KeyStep]] = []
    for char in text:
        step = tables[0].get(char)
        if step is not None and any(table.get(char) != step for table in tables[1:]):
            step = None
        steps.append(step)
    return steps


def kde_layout_index() -> Optional[int]:
    """Active Plasma layout index, or None (blocking D-Bus call, not on GTK)."""
    from ..ui.keyboard_backends.layout_key_map import _kde_dbus_layout_index

    return _kde_dbus_layout_index()


def _load_gi() -> Tuple[Any, Any]:
    """Import Gdk 3 and GLib; only called on the GTK thread or to schedule onto it."""
    import gi

    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, GLib

    return Gdk, GLib


class GdkKeymapWatcher:
    """Keeps a ``KeymapSnapshot`` of the native Wayland keymap up to date.

    All Gdk access happens on the GTK main loop: ``start`` only schedules the
    attach there. Injection threads read ``snapshot``, which is replaced
    wholesale, never mutated. It stays None without a native Wayland display
    (X11, ``GDK_BACKEND=x11``, no main loop), which keeps the keysym path.
    """

    def __init__(self) -> None:
        self.snapshot: Optional[KeymapSnapshot] = None
        self._keymap: Any = None
        self._handler: Optional[int] = None
        self._stopped = False

    def start(self) -> None:
        """Schedule the attach on the GTK main loop."""
        try:
            _, glib = _load_gi()
            glib.idle_add(self._attach)
        except Exception as e:
            logger.debug(f"Keymap watcher unavailable: {e}")

    def stop(self) -> None:
        """Disconnect from the keymap and drop the snapshot."""
        self._stopped = True
        self.snapshot = None
        if self._keymap is not None and self._handler is not None:
            try:
                self._keymap.disconnect(self._handler)
            except Exception as e:
                logger.debug(f"Could not disconnect keymap watcher: {e}")
        self._keymap = None
        self._handler = None

    def _attach(self) -> bool:
        if self._stopped:
            return False
        try:
            gdk, _ = _load_gi()
            display = gdk.Display.get_default()
            display_type = display.__gtype__.name if display is not None else None
            if display_type != "GdkWaylandDisplay":
                logger.info(
                    "Portal keycode typing disabled: GTK display is %s, not native Wayland",
                    display_type,
                )
                return False
            keymap = gdk.Keymap.get_for_display(display)
            self._keymap = keymap
            self._handler = keymap.connect("keys-changed", self._on_keys_changed)
            self._rebuild(gdk)
        except Exception as e:
            logger.warning(f"Could not read the Wayland keymap; portal keeps keysyms: {e}")
        return False

    def _on_keys_changed(self, _keymap: Any) -> None:
        try:
            gdk, _ = _load_gi()
            self._rebuild(gdk)
        except Exception as e:
            self.snapshot = None
            logger.warning(f"Could not rebuild the Wayland keymap; portal keeps keysyms: {e}")

    def _rebuild(self, gdk: Any) -> None:
        keymap = self._keymap

        def translate(keycode: int, state: int, group: int) -> Optional[Tuple[int, int]]:
            ok, keyval, effective_group, _level, _consumed = keymap.translate_keyboard_state(
                keycode, state, group
            )
            return (keyval, effective_group) if ok else None

        snapshot = build_snapshot(translate, gdk.keyval_to_unicode)
        if self._stopped:
            return
        if snapshot is not None and snapshot.shift is None and self.snapshot is not None:
            # KWin's transient one-key keymap for a keysym outside the layout;
            # the user's map comes back right after, so keep the last real one.
            logger.debug("Ignoring a keymap without Shift (KWin keysym fallback)")
            return
        self.snapshot = snapshot
        if snapshot is None:
            logger.info("Wayland keymap is empty; portal keeps keysyms")
            return
        logger.info(
            "Portal keycode typing ready: %d layout group(s), %d characters, Shift=%s AltGr=%s",
            len(snapshot.groups),
            sum(len(table) for table in snapshot.groups),
            snapshot.shift,
            snapshot.level3,
        )
