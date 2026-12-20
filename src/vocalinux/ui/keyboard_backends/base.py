"""
Base class for keyboard backends.

All keyboard backends must inherit from this class and implement
the required methods.
"""

import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable, Optional, Tuple, cast

from .hold_or_double_tap import HoldOrDoubleTapDetector

logger = logging.getLogger(__name__)

Callback = Callable[[], None]

# Supported double-tap shortcut keys
# Maps shortcut string -> modifier key name used by backends
# "ctrl" means either side; "left_ctrl"/"right_ctrl" means specific side
SUPPORTED_SHORTCUTS = {
    # Either side (backward-compatible)
    "ctrl+ctrl": "ctrl",
    "alt+alt": "alt",
    "shift+shift": "shift",
    # Left side only
    "left_ctrl+left_ctrl": "left_ctrl",
    "left_alt+left_alt": "left_alt",
    "left_shift+left_shift": "left_shift",
    # Right side only
    "right_ctrl+right_ctrl": "right_ctrl",
    "right_alt+right_alt": "right_alt",
    "right_shift+right_shift": "right_shift",
}

# Human-readable names for shortcuts (mode-agnostic base names)
SHORTCUT_DISPLAY_NAMES = {
    "ctrl+ctrl": "Ctrl (either side)",
    "alt+alt": "Alt (either side)",
    "shift+shift": "Shift (either side)",
    "left_ctrl+left_ctrl": "Left Ctrl",
    "left_alt+left_alt": "Left Alt",
    "left_shift+left_shift": "Left Shift",
    "right_ctrl+right_ctrl": "Right Ctrl",
    "right_alt+right_alt": "Right Alt",
    "right_shift+right_shift": "Right Shift",
}

# Grouping for UI display: maps group label -> list of shortcut IDs
SHORTCUT_GROUPS = {
    "Either Side": ["ctrl+ctrl", "alt+alt", "shift+shift"],
    "Left Side": ["left_ctrl+left_ctrl", "left_alt+left_alt", "left_shift+left_shift"],
    "Right Side": ["right_ctrl+right_ctrl", "right_alt+right_alt", "right_shift+right_shift"],
}

# Mode-specific display names (format: {shortcut: {mode: display_name}})
SHORTCUT_MODE_DISPLAY_NAMES = {
    "ctrl+ctrl": {
        "toggle": "Double-tap Ctrl",
        "push_to_talk": "Hold Ctrl",
    },
    "alt+alt": {
        "toggle": "Double-tap Alt",
        "push_to_talk": "Hold Alt",
    },
    "shift+shift": {
        "toggle": "Double-tap Shift",
        "push_to_talk": "Hold Shift",
    },
    "left_ctrl+left_ctrl": {
        "toggle": "Double-tap Left Ctrl",
        "push_to_talk": "Hold Left Ctrl",
    },
    "left_alt+left_alt": {
        "toggle": "Double-tap Left Alt",
        "push_to_talk": "Hold Left Alt",
    },
    "left_shift+left_shift": {
        "toggle": "Double-tap Left Shift",
        "push_to_talk": "Hold Left Shift",
    },
    "right_ctrl+right_ctrl": {
        "toggle": "Double-tap Right Ctrl",
        "push_to_talk": "Hold Right Ctrl",
    },
    "right_alt+right_alt": {
        "toggle": "Double-tap Right Alt",
        "push_to_talk": "Hold Right Alt",
    },
    "right_shift+right_shift": {
        "toggle": "Double-tap Right Shift",
        "push_to_talk": "Hold Right Shift",
    },
}

# Hold Right Alt (Option on Mac-layout keyboards). Avoids double-tap Ctrl
# colliding with common desktop/app shortcuts out of the box.
DEFAULT_SHORTCUT = "right_alt+right_alt"

# Supported shortcut modes
SHORTCUT_MODES = {
    "toggle": "Toggle (double-tap to start/stop)",
    "push_to_talk": "Push-to-Talk (hold to speak)",
    "hold_or_double_tap": "Hold to talk, double-tap for hands-free",
}

DEFAULT_SHORTCUT_MODE = "push_to_talk"


# ---------------------------------------------------------------------------
# Generalized shortcut parsing (modifier-only gestures AND modifier+key combos)
#
# The legacy model only allowed a single modifier ("ctrl+ctrl") used as a
# double-tap / hold gesture. The parser below additionally accepts combos such
# as "alt+r" or "ctrl+alt+r": one or more modifiers plus exactly one ordinary
# key. Backends resolve the canonical key tokens below to their own key codes.
# ---------------------------------------------------------------------------

# Canonical modifier tokens accepted in a shortcut string.
MODIFIER_NAMES = {
    "ctrl",
    "alt",
    "shift",
    "super",
    "left_ctrl",
    "left_alt",
    "left_shift",
    "right_ctrl",
    "right_alt",
    "right_shift",
}

# The physical modifier keys each token can satisfy. The side-agnostic family
# name covers both hands ("ctrl" fires on either Ctrl key), while left_/right_
# tokens cover one side only. Two gestures are the same to a backend whenever
# the key sets they can fire on overlap (#880).
MODIFIER_KEY_SIDES: dict[str, frozenset] = {
    "ctrl": frozenset({"left_ctrl", "right_ctrl"}),
    "alt": frozenset({"left_alt", "right_alt"}),
    "shift": frozenset({"left_shift", "right_shift"}),
    "super": frozenset({"left_super", "right_super"}),
    "left_ctrl": frozenset({"left_ctrl"}),
    "right_ctrl": frozenset({"right_ctrl"}),
    "left_alt": frozenset({"left_alt"}),
    "right_alt": frozenset({"right_alt"}),
    "left_shift": frozenset({"left_shift"}),
    "right_shift": frozenset({"right_shift"}),
}

# Shortcut tokens that resolve to the same physical main key.
_MAIN_KEY_ALIASES: dict[str, str] = {
    "return": "enter",
    "escape": "esc",
}

# Fixed Linux evdev keycodes -> canonical keypad token. On X11 and Wayland,
# XKB/GDK hardware keycodes are evdev + 8.
EVDEV_KEYPAD_CODE_TO_TOKEN: dict[int, str] = {
    82: "kp_0",  # KEY_KP0
    79: "kp_1",  # KEY_KP1
    80: "kp_2",  # KEY_KP2
    81: "kp_3",  # KEY_KP3
    75: "kp_4",  # KEY_KP4
    76: "kp_5",  # KEY_KP5
    77: "kp_6",  # KEY_KP6
    71: "kp_7",  # KEY_KP7
    72: "kp_8",  # KEY_KP8
    73: "kp_9",  # KEY_KP9
    83: "kp_decimal",  # KEY_KPDOT
    78: "kp_add",  # KEY_KPPLUS
    74: "kp_subtract",  # KEY_KPMINUS
    55: "kp_multiply",  # KEY_KPASTERISK
    98: "kp_divide",  # KEY_KPSLASH
    96: "kp_enter",  # KEY_KPENTER
}

XKB_HARDWARE_KEYPAD_TOKENS: dict[int, str] = {
    code + 8: token for code, token in EVDEV_KEYPAD_CODE_TO_TOKEN.items()
}

KEYPAD_TOKEN_TO_EVDEV_NAME: dict[str, str] = {
    "kp_0": "KEY_KP0",
    "kp_1": "KEY_KP1",
    "kp_2": "KEY_KP2",
    "kp_3": "KEY_KP3",
    "kp_4": "KEY_KP4",
    "kp_5": "KEY_KP5",
    "kp_6": "KEY_KP6",
    "kp_7": "KEY_KP7",
    "kp_8": "KEY_KP8",
    "kp_9": "KEY_KP9",
    "kp_decimal": "KEY_KPDOT",
    "kp_add": "KEY_KPPLUS",
    "kp_subtract": "KEY_KPMINUS",
    "kp_multiply": "KEY_KPASTERISK",
    "kp_divide": "KEY_KPSLASH",
    "kp_enter": "KEY_KPENTER",
}

# Canonical punctuation/symbol token -> printable character (single source of
# truth shared by settings capture, X11 pynput matching, and Wayland evdev XKB
# layout resolution). Covers US and international ISO layouts (latam, es, fr,
# de, it, pt, br, Nordic, etc.).
PUNCTUATION_TOKEN_TO_CHAR: dict[str, str] = {
    "comma": ",",
    "period": ".",
    "slash": "/",
    "semicolon": ";",
    "apostrophe": "'",
    "grave": "`",
    "minus": "-",
    "equal": "=",
    "leftbracket": "[",
    "rightbracket": "]",
    "backslash": "\\",
    "less": "<",
    "greater": ">",
    "plus": "+",
    "asterisk": "*",
    "bar": "|",
    "questiondown": "¿",
    "exclamdown": "¡",
    "question": "?",
    "exclam": "!",
    "numbersign": "#",
    "dollar": "$",
    "ampersand": "&",
    "quotedbl": '"',
    "parenleft": "(",
    "parenright": ")",
    "colon": ":",
    "underscore": "_",
    "at": "@",
    "braceleft": "{",
    "braceright": "}",
    "asciicircum": "^",
    "asciitilde": "~",
    "percent": "%",
    "section": "§",
    "degree": "°",
    "guillemotleft": "«",
    "guillemotright": "»",
}

CHAR_TO_PUNCTUATION_TOKEN: dict[str, str] = {
    ch: token for token, ch in PUNCTUATION_TOKEN_TO_CHAR.items()
}

# X11/XKB dead-key keysyms that sit at level 0 on international layouts
# (e.g. dead_acute on latam, dead_circumflex on de/fr, dead_grave on es).
DEAD_KEYSYM_TO_TOKEN: dict[int, str] = {
    0xFE50: "dead_grave",
    0xFE51: "dead_acute",
    0xFE52: "dead_circumflex",
    0xFE53: "dead_tilde",
    0xFE57: "dead_diaeresis",
}

DEAD_KEY_TOKENS: frozenset[str] = frozenset(DEAD_KEYSYM_TO_TOKEN.values())

# Media/multimedia keys (#1071). These are ordinary main keys on both X11 and
# Wayland: the kernel reports them as KEY_* codes, XKB maps them to XF86XK_*
# keysyms through `symbols/inet`, and libinput handles them like F1-F12. They
# were previously rejected as unknown tokens, so none of them could be bound.
#
# One table is the single source of truth for all three resolution paths:
#   * evdev/Wayland: ``evdev_names`` are the KEY_* names in
#     linux/input-event-codes.h and ``evdev_codes`` their numeric values. A
#     token carries every kernel key whose XKB binding produces one of its
#     keysyms — xkeyboard-config maps the same XF86 keysym from more than one
#     physical key (XF86Mail from both KEY_MAIL 155 and KEY_EMAIL 215,
#     XF86AudioPlay/XF86AudioPause from KEY_PLAYPAUSE 164 and KEY_PAUSECD
#     201, plus KEY_PLAYCD 200 and KEY_PLAY 207 on the full map), so a
#     binding must fire through whichever key the keyboard reports.
#   * X11/pynput: ``keysyms`` are the X11 keysyms bound to those kernel keys.
#   * X11 capture: XKB hardware keycodes are ``evdev code + 8``, so the GDK
#     recorder resolves the same tokens through its own hardware path.
# The XF86XK_* names carry the kernel key in their trailing comment in
# xorgproto's XF86keysym.h; where a key maps to a differently named keysym the
# file also lists it under "Use:". Both are recorded here so a rebind of the
# name alone cannot silently break the binding.
MEDIA_KEY_TOKENS: dict[str, dict[str, object]] = {
    "mute": {"evdev_names": ("KEY_MUTE",), "evdev_codes": (113,), "keysyms": (0x1008FF12,)},
    "volumedown": {
        "evdev_names": ("KEY_VOLUMEDOWN",),
        "evdev_codes": (114,),
        "keysyms": (0x1008FF11,),
    },
    "volumeup": {
        "evdev_names": ("KEY_VOLUMEUP",),
        "evdev_codes": (115,),
        "keysyms": (0x1008FF13,),
    },
    # XF86AudioPlay and XF86AudioPause share KEY_PLAYPAUSE, so the token
    # accepts both keysyms a level-1 XKB map can report. On the full map
    # KEY_PAUSECD (201) sends XF86AudioPause, and KEY_PLAYCD (200) and
    # KEY_PLAY (207) send XF86AudioPlay, so all four keys toggle playback.
    "playpause": {
        "evdev_names": ("KEY_PLAYPAUSE", "KEY_PAUSECD", "KEY_PLAYCD", "KEY_PLAY"),
        "evdev_codes": (164, 201, 200, 207),
        "keysyms": (0x1008FF14, 0x1008FF31),
    },
    "nextsong": {
        "evdev_names": ("KEY_NEXTSONG",),
        "evdev_codes": (163,),
        "keysyms": (0x1008FF17,),
    },
    "previoussong": {
        "evdev_names": ("KEY_PREVIOUSSONG",),
        "evdev_codes": (165,),
        "keysyms": (0x1008FF16,),
    },
    # XF86AudioStop and XF86Eject share KEY_STOPCD on the basic media map.
    "stop": {
        "evdev_names": ("KEY_STOPCD",),
        "evdev_codes": (166,),
        "keysyms": (0x1008FF15,),
    },
    "homepage": {
        "evdev_names": ("KEY_HOMEPAGE",),
        "evdev_codes": (172,),
        "keysyms": (0x1008FF18,),
    },
    # XF86Mail comes from both KEY_MAIL (155) and KEY_EMAIL (215) —
    # symbols/inet binds the keysym on <I163> and <I223> alike.
    "mail": {
        "evdev_names": ("KEY_MAIL", "KEY_EMAIL"),
        "evdev_codes": (155, 215),
        "keysyms": (0x1008FF19,),
    },
    # XF86Messenger is bound to KEY_CHAT (216); KEY_MESSENGER (430) is a
    # separate key that xorgproto only records as an alias, with no XKB
    # binding, so it cannot produce the keysym.
    "messenger": {
        "evdev_names": ("KEY_CHAT",),
        "evdev_codes": (216,),
        "keysyms": (0x1008FF8E,),
    },
    "search": {"evdev_names": ("KEY_SEARCH",), "evdev_codes": (217,), "keysyms": (0x1008FF1B,)},
    "calculator": {
        "evdev_names": ("KEY_CALC",),
        "evdev_codes": (140,),
        "keysyms": (0x1008FF1D,),
    },
    "sleep": {"evdev_names": ("KEY_SLEEP",), "evdev_codes": (142,), "keysyms": (0x1008FF2F,)},
    "battery": {
        "evdev_names": ("KEY_BATTERY",),
        "evdev_codes": (236,),
        "keysyms": (0x1008FF93,),
    },
    "wlan": {"evdev_names": ("KEY_WLAN",), "evdev_codes": (238,), "keysyms": (0x1008FF95,)},
    "bluetooth": {
        "evdev_names": ("KEY_BLUETOOTH",),
        "evdev_codes": (237,),
        "keysyms": (0x1008FF94,),
    },
    "brightnessdown": {
        "evdev_names": ("KEY_BRIGHTNESSDOWN",),
        "evdev_codes": (224,),
        "keysyms": (0x1008FF03,),
    },
    "brightnessup": {
        "evdev_names": ("KEY_BRIGHTNESSUP",),
        "evdev_codes": (225,),
        "keysyms": (0x1008FF02,),
    },
    # Not XF86 keys: Pause and Scroll Lock keep their own core keysyms
    # (XK_Pause 0xff13, XK_Scroll_Lock 0xff14), and the kernel reports Scroll
    # Lock as KEY_SCROLLLOCK.
    "pause": {"evdev_names": ("KEY_PAUSE",), "evdev_codes": (119,), "keysyms": (0xFF13,)},
    "scrolllock": {
        "evdev_names": ("KEY_SCROLLLOCK",),
        "evdev_codes": (70,),
        "keysyms": (0xFF14,),
    },
}

# Human-readable names for the media tokens above (used in display labels).
_MEDIA_KEY_LABELS: dict[str, str] = {
    "mute": "Mute",
    "volumedown": "Volume Down",
    "volumeup": "Volume Up",
    "playpause": "Play/Pause",
    "nextsong": "Next Track",
    "previoussong": "Previous Track",
    "stop": "Stop",
    "homepage": "Home Page",
    "mail": "Mail",
    "messenger": "Messenger",
    "search": "Search",
    "calculator": "Calculator",
    "sleep": "Sleep",
    "battery": "Battery",
    "wlan": "WLAN",
    "bluetooth": "Bluetooth",
    "brightnessdown": "Brightness Down",
    "brightnessup": "Brightness Up",
    "pause": "Pause",
    "scrolllock": "Scroll Lock",
}

MEDIA_KEY_TOKENS_SET: frozenset[str] = frozenset(MEDIA_KEY_TOKENS)

# Main-key token -> its primary kernel KEY_* name, for the backends that need
# a name (the first physical key of the token's set).
MEDIA_TOKEN_TO_EVDEV_NAME: dict[str, str] = {
    token: cast(tuple[str, ...], entry["evdev_names"])[0]
    for token, entry in MEDIA_KEY_TOKENS.items()
}

# evdev key code -> main-key token, for the GDK recorder and the Wayland
# listener's code match (XKB hardware keycodes are `evdev code + 8`, so the
# recorder needs the numeric form, not the ecodes name). Every physical key
# of a token resolves to it.
MEDIA_EVDEV_CODE_TO_TOKEN: dict[int, str] = {
    code: token
    for token, entry in MEDIA_KEY_TOKENS.items()
    for code in cast(tuple[int, ...], entry["evdev_codes"])
}

# Main-key token -> every numeric evdev code that produces its keysym, for
# callers that must not depend on python-evdev being importable (device
# discovery, capture helpers).
MEDIA_TOKEN_TO_EVDEV_CODES: dict[str, tuple[int, ...]] = {
    token: cast(tuple[int, ...], entry["evdev_codes"]) for token, entry in MEDIA_KEY_TOKENS.items()
}

# Backwards-compatible single-code view: the token's primary evdev code.
MEDIA_TOKEN_TO_EVDEV_CODE: dict[str, int] = {
    token: cast(tuple[int, ...], entry["evdev_codes"])[0]
    for token, entry in MEDIA_KEY_TOKENS.items()
}

# X11 keysym -> main-key token, for the pynput listener and the GDK recorder.
MEDIA_KEYSYM_TO_TOKEN: dict[int, str] = {
    cast(int, keysym): token
    for token, entry in MEDIA_KEY_TOKENS.items()
    for keysym in cast(tuple[int, ...], entry["keysyms"])
}

# XKB hardware keycode (evdev code + 8) -> main-key token, for the paths that
# only see a hardware keycode: the GDK capture dialog and the pynput listener's
# X11 key resolver. Both must agree, or a recorded binding never fires.
XKB_HARDWARE_MEDIA_TOKENS: dict[int, str] = {
    code + 8: token for code, token in MEDIA_EVDEV_CODE_TO_TOKEN.items()
}

# Named (non-alphanumeric) main keys accepted in a combo. Single letters/digits
# and function keys (f1-f24) are accepted by rule and need not be listed here.
_NAMED_MAIN_KEYS: set[str] = (
    {
        "space",
        "tab",
        "enter",
        "return",
        "esc",
        "escape",
        "backspace",
        "delete",
        "insert",
        "home",
        "end",
        "pageup",
        "pagedown",
        "up",
        "down",
        "left",
        "right",
    }
    | set(KEYPAD_TOKEN_TO_EVDEV_NAME.keys())
    | set(PUNCTUATION_TOKEN_TO_CHAR.keys())
    | set(DEAD_KEY_TOKENS)
    | MEDIA_KEY_TOKENS_SET
)

_FUNCTION_KEY_RE = re.compile(r"f([1-9]|1[0-9]|2[0-4])$")

_MODIFIER_LABELS = {
    "ctrl": "Ctrl",
    "alt": "Alt",
    "shift": "Shift",
    "super": "Super",
    "left_ctrl": "Left Ctrl",
    "left_alt": "Left Alt",
    "left_shift": "Left Shift",
    "right_ctrl": "Right Ctrl",
    "right_alt": "Right Alt",
    "right_shift": "Right Shift",
}

_NAMED_KEY_LABELS: dict[str, str] = {
    "space": "Space",
    "tab": "Tab",
    "enter": "Enter",
    "return": "Enter",
    "esc": "Esc",
    "escape": "Esc",
    "backspace": "Backspace",
    "delete": "Delete",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "PageUp",
    "pagedown": "PageDown",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "kp_0": "Numpad 0",
    "kp_1": "Numpad 1",
    "kp_2": "Numpad 2",
    "kp_3": "Numpad 3",
    "kp_4": "Numpad 4",
    "kp_5": "Numpad 5",
    "kp_6": "Numpad 6",
    "kp_7": "Numpad 7",
    "kp_8": "Numpad 8",
    "kp_9": "Numpad 9",
    "kp_decimal": "Numpad .",
    "kp_add": "Numpad +",
    "kp_subtract": "Numpad -",
    "kp_multiply": "Numpad *",
    "kp_divide": "Numpad /",
    "kp_enter": "Numpad Enter",
    **PUNCTUATION_TOKEN_TO_CHAR,
    "dead_grave": "`",
    "dead_acute": "´",
    "dead_circumflex": "^",
    "dead_tilde": "~",
    "dead_diaeresis": "¨",
    **_MEDIA_KEY_LABELS,
}


def normalize_main_key_token(token: str) -> str:
    """Resolve main-key aliases (e.g. ``return`` -> ``enter``) to canonical form."""
    return _MAIN_KEY_ALIASES.get(token, token)


def is_modifier_token(token: str) -> bool:
    """Return True if a token names a modifier key."""
    return token in MODIFIER_NAMES


def is_main_key_token(token: str) -> bool:
    """Return True if a token names a valid non-modifier (main) key."""
    if len(token) == 1 and token.isalnum():
        return True
    if _FUNCTION_KEY_RE.fullmatch(token):
        return True
    return token in _NAMED_MAIN_KEYS


@dataclass(frozen=True)
class ShortcutSpec:
    """Structured representation of a parsed shortcut.

    - Pure-modifier gesture (legacy): ``modifiers=("ctrl",), key=None`` parsed
      from "ctrl+ctrl". The double-tap / hold gesture applies to that modifier.
    - Combo: ``modifiers=("alt",), key="r"`` parsed from "alt+r"; may carry
      several modifiers, e.g. ``modifiers=("ctrl", "alt"), key="r"``.
    - Bare function key: ``modifiers=(), key="f10"`` parsed from "f10".
    """

    modifiers: Tuple[str, ...]
    key: Optional[str] = None

    @property
    def is_combo(self) -> bool:
        """True if this shortcut has a main key (combo or bare function key)."""
        return self.key is not None

    @property
    def primary_modifier(self) -> str:
        """First modifier, or the bare main key when there are no modifiers."""
        if self.modifiers:
            return self.modifiers[0]
        return self.key or ""

    def canonical(self) -> str:
        """Canonical shortcut string (round-trips through parse_shortcut_spec)."""
        if self.key is None:
            return f"{self.modifiers[0]}+{self.modifiers[0]}"
        return "+".join((*self.modifiers, self.key))


def parse_shortcut_spec(shortcut_string: str) -> ShortcutSpec:
    """Parse a shortcut string into a :class:`ShortcutSpec`.

    Accepts legacy pure-modifier forms ("ctrl+ctrl", "left_shift+left_shift"),
    modifier+key combos ("alt+r", "ctrl+alt+r"), bare function keys ("f10"),
    and bare media keys ("mute", "playpause", "mail", "pause", "scrolllock").

    Raises:
        ValueError: if the string is empty, malformed, contains an unknown key,
            has more than one non-modifier key, or is a bare single modifier
            (a pure-modifier gesture must use the doubled form, e.g. "ctrl+ctrl").
    """
    if not shortcut_string or not shortcut_string.strip():
        raise ValueError("Empty shortcut string")

    tokens = [t.strip() for t in shortcut_string.lower().strip().split("+")]
    if any(t == "" for t in tokens):
        raise ValueError(f"Malformed shortcut: {shortcut_string}")

    modifiers = []
    main_key = None
    for token in tokens:
        if is_modifier_token(token):
            modifiers.append(token)
        elif is_main_key_token(token):
            if main_key is not None:
                raise ValueError(
                    f"Shortcut may contain only one non-modifier key: {shortcut_string}"
                )
            main_key = token
        else:
            raise ValueError(f"Unknown key in shortcut: {token!r}")

    if not modifiers:
        # A bare key needs no modifier when it cannot collide with typing:
        # function keys and media keys are never characters. A bare letter,
        # digit, punctuation key, or bare modifier stays invalid.
        if main_key is not None and (
            _FUNCTION_KEY_RE.fullmatch(main_key) or main_key in MEDIA_KEY_TOKENS_SET
        ):
            return ShortcutSpec(modifiers=(), key=main_key)
        raise ValueError(f"Shortcut needs at least one modifier: {shortcut_string}")

    # Deduplicate modifiers while preserving order ("ctrl+ctrl" -> ("ctrl",)).
    unique_modifiers = tuple(dict.fromkeys(modifiers))

    if main_key is None:
        # Pure-modifier gesture. Require the legacy doubled form (two identical
        # modifier tokens) so a bare "ctrl" stays invalid and "ctrl+alt" (an
        # ambiguous gesture target) is rejected.
        if len(modifiers) < 2 or len(unique_modifiers) != 1:
            raise ValueError(
                f"Modifier-only shortcut must double a single modifier: {shortcut_string}"
            )
        return ShortcutSpec(modifiers=unique_modifiers, key=None)

    return ShortcutSpec(modifiers=unique_modifiers, key=main_key)


def is_valid_shortcut(shortcut_string: str) -> bool:
    """Return True if the string parses as a valid shortcut."""
    try:
        parse_shortcut_spec(shortcut_string)
        return True
    except (ValueError, AttributeError):
        return False


def _combo_physical_evdev_codes(token: str) -> set[int]:
    """Return the active-layout physical evdev codes for a combo main key."""
    try:
        from .evdev_backend import evdev_codes_for_key
    except ImportError:
        return set()
    return evdev_codes_for_key(token)


def shortcut_gesture(shortcut_string: str) -> Optional[Tuple[str, frozenset]]:
    """The physical gesture a shortcut string describes, as backends match it.

    A pure-modifier hold normalizes to ``("hold", sides)``: the set of
    physical keys whose press fires it, so "ctrl+ctrl" and
    "left_ctrl+left_ctrl" overlap on the left Ctrl key. A combo normalizes to
    ``("combo", {main key})`` because backends fire on the main key while
    every required modifier is held — extra held keys do not block a combo,
    so any two combos on the same key can both fire. Tokens that alias to the
    same physical key ("return"/"enter", "escape"/"esc") normalize together.

    Returns None when the string does not parse.
    """
    try:
        spec = parse_shortcut_spec(shortcut_string)
    except (ValueError, AttributeError):
        return None
    if spec.key is None:
        return ("hold", MODIFIER_KEY_SIDES[spec.modifiers[0]])
    return ("combo", frozenset({_MAIN_KEY_ALIASES.get(spec.key, spec.key)}))


def shortcut_gestures_collide(first: str, second: str) -> bool:
    """Whether two shortcut strings can be triggered by the same gesture (#805).

    String comparison alone misses gestures the backends treat as identical,
    like "ctrl+alt+r" vs "alt+ctrl+r", "ctrl+ctrl" vs "left_ctrl+left_ctrl",
    or shifted/unshifted pairs that resolve to the same physical key under the
    active keyboard layout (e.g. "ctrl+shift+0" vs "ctrl+shift+equal" on
    ``latam``, or "ctrl+shift+0" vs "ctrl+shift+parenright" on ``us``).
    """
    first_gesture = shortcut_gesture(first)
    second_gesture = shortcut_gesture(second)
    if first_gesture is None or second_gesture is None:
        return False
    if first_gesture[0] != second_gesture[0]:
        # A modifier press and a main-key press are different trigger events.
        return False
    if first_gesture[1] & second_gesture[1]:
        return True
    if first_gesture[0] == "combo":
        first_token = next(iter(first_gesture[1]))
        second_token = next(iter(second_gesture[1]))
        try:
            from .layout_key_map import resolve_base_key_token

            if resolve_base_key_token(first_token) == resolve_base_key_token(second_token):
                return True
        except ImportError:
            pass
        first_codes = _combo_physical_evdev_codes(first_token)
        second_codes = _combo_physical_evdev_codes(second_token)
        if first_codes and first_codes & second_codes:
            return True
    return False


def _main_key_label(token: str) -> str:
    """Human-readable label for a main-key token (e.g. 'r' -> 'R')."""
    if token in _NAMED_KEY_LABELS:
        return _NAMED_KEY_LABELS[token]
    return token.upper()


def format_shortcut_label(spec: ShortcutSpec) -> str:
    """Human-readable label for a spec, e.g. 'Alt+R' or 'Ctrl (either side)'."""
    if not spec.is_combo:
        legacy_id = spec.canonical()
        if legacy_id in SHORTCUT_DISPLAY_NAMES:
            return SHORTCUT_DISPLAY_NAMES[legacy_id]
        return _MODIFIER_LABELS.get(spec.primary_modifier, spec.primary_modifier)
    parts = [_MODIFIER_LABELS.get(m, m) for m in spec.modifiers]
    parts.append(_main_key_label(cast(str, spec.key)))
    return "+".join(parts)


def get_shortcut_display_name(shortcut: str, mode: Optional[str] = None) -> str:
    """
    Get a human-readable display name for a shortcut.

    Args:
        shortcut: The shortcut string (e.g., "ctrl+ctrl")
        mode: Optional mode string. If provided, returns mode-specific name.

    Returns:
        A human-readable display name for the shortcut
    """
    # Legacy shortcuts keep their exact curated wording.
    if mode and shortcut in SHORTCUT_MODE_DISPLAY_NAMES:
        labels = SHORTCUT_MODE_DISPLAY_NAMES[shortcut]
        if mode in labels:
            return labels[mode]
        if mode == "hold_or_double_tap":
            return f"Hold or double-tap {SHORTCUT_DISPLAY_NAMES.get(shortcut, shortcut)}"
        return SHORTCUT_DISPLAY_NAMES.get(shortcut, shortcut)
    if shortcut in SHORTCUT_DISPLAY_NAMES:
        return SHORTCUT_DISPLAY_NAMES[shortcut]

    # Generated names for combos (and any non-legacy shortcut).
    try:
        spec = parse_shortcut_spec(shortcut)
    except ValueError:
        return shortcut
    label = format_shortcut_label(spec)
    if mode == "toggle":
        return f"Press {label}" if spec.is_combo else f"Double-tap {label}"
    if mode == "push_to_talk":
        return f"Hold {label}"
    if mode == "hold_or_double_tap":
        return f"Hold or double-tap {label}"
    return label


def parse_shortcut(shortcut_string: str) -> str:
    """
    Parse a shortcut string and return its primary modifier key name.

    Retained for backward compatibility. Accepts legacy pure-modifier shortcuts
    ("ctrl+ctrl"), modifier+key combos ("alt+r"), and bare function keys ("f10").
    For combos the first (primary) modifier is returned; for bare function keys
    the key token is returned.

    Args:
        shortcut_string: The shortcut string (e.g., "ctrl+ctrl", "alt+r")

    Returns:
        The primary modifier key name (e.g., "ctrl", "alt")

    Raises:
        ValueError: If the shortcut string is not recognized
    """
    try:
        spec = parse_shortcut_spec(shortcut_string)
    except ValueError:
        raise ValueError(
            f"Unsupported shortcut: {shortcut_string}. "
            f"Supported shortcuts: {', '.join(SUPPORTED_SHORTCUTS.keys())}"
        )
    return spec.primary_modifier


class KeyboardBackend(ABC):
    """
    Abstract base class for keyboard backends.

    Each backend must implement methods for starting/stopping keyboard
    event listening and registering callbacks for specific shortcuts.
    """

    def __init__(self, shortcut: str = DEFAULT_SHORTCUT, mode: str = DEFAULT_SHORTCUT_MODE):
        """
        Initialize the keyboard backend.

        Args:
            shortcut: The shortcut string to listen for (e.g., "ctrl+ctrl")
            mode: The shortcut mode ("toggle" or "push_to_talk")
        """
        self.active = False
        self.double_tap_callback: Optional[Callback] = None
        self.key_press_callback: Optional[Callback] = None
        self.key_release_callback: Optional[Callback] = None
        self._shortcut = shortcut
        self._mode = mode
        self._spec = parse_shortcut_spec(shortcut)
        self._modifier_key = self._spec.primary_modifier
        self.pass_shortcut_to_apps = False
        # Hands-free callbacks for the hold_or_double_tap mode. Kept separate
        # from press/release so switching a running session to hands-free and
        # stopping it stay distinguishable from an ordinary hold release.
        self.hands_free_start_callback: Optional[Callback] = None
        self.hands_free_stop_callback: Optional[Callback] = None
        self._gesture: Optional[HoldOrDoubleTapDetector] = None
        # Last real release callback. A listener restart clears and re-registers
        # callbacks while a queued stop may still be waiting to run.
        self._gesture_stop_callback: Optional[Callback] = None
        self._gesture_fallback_logged = False

    def set_pass_shortcut_to_apps(self, enabled: bool) -> None:
        """Forward hotkey events to applications while detecting gestures."""
        self.pass_shortcut_to_apps = bool(enabled)

    @property
    def spec(self) -> ShortcutSpec:
        """Get the parsed shortcut specification."""
        return self._spec

    @property
    def shortcut(self) -> str:
        """Get the current shortcut string."""
        return self._shortcut

    @property
    def mode(self) -> str:
        """Get the current shortcut mode."""
        return self._mode

    def set_mode(self, mode: str) -> None:
        """
        Update the shortcut mode.

        Args:
            mode: The new mode ("toggle", "push_to_talk", or
                "hold_or_double_tap")
        """
        if mode not in SHORTCUT_MODES:
            raise ValueError(f"Invalid mode: {mode}. Must be one of {list(SHORTCUT_MODES.keys())}")
        self._mode = mode
        # Drop any in-flight gesture state (timers, held sources) so the old
        # mode can never act on events delivered under the new one.
        self._reset_gesture()
        if mode == "hold_or_double_tap" and self._spec.is_combo:
            self._log_gesture_fallback_once()

    @property
    def modifier_key(self) -> str:
        """Get the modifier key being watched for double-tap."""
        return self._modifier_key

    def set_shortcut(self, shortcut: str) -> None:
        """
        Update the shortcut to listen for.

        Args:
            shortcut: The new shortcut string (e.g., "ctrl+ctrl", "alt+r")
        """
        self._reset_gesture()
        changed = shortcut != self._shortcut
        self._spec = parse_shortcut_spec(shortcut)
        self._modifier_key = self._spec.primary_modifier
        self._shortcut = shortcut
        if changed:
            self._gesture_fallback_logged = False
        if self._mode == "hold_or_double_tap" and self._spec.is_combo:
            self._log_gesture_fallback_once()

    @abstractmethod
    def start(self) -> bool:
        """
        Start listening for keyboard events.

        Returns:
            True if the backend started successfully, False otherwise
        """
        pass

    @abstractmethod
    def stop(self) -> None:
        """Stop listening for keyboard events."""
        pass

    @abstractmethod
    def is_available(self) -> bool:
        """
        Check if this backend is available on the current system.

        Returns:
            True if the backend can be used, False otherwise
        """
        pass

    @abstractmethod
    def get_permission_hint(self) -> Optional[str]:
        """
        Get a hint message if permissions are missing.

        Returns:
            A string explaining how to fix permissions, or None if permissions are OK
        """
        pass

    # -- hold_or_double_tap gesture support --------------------------------

    @property
    def hold_or_double_tap_active(self) -> bool:
        """True when this backend should drive the gesture state machine."""
        return self._mode == "hold_or_double_tap" and not self._spec.is_combo

    def _log_gesture_fallback_once(self) -> None:
        """Explain why a combo shortcut keeps push-to-talk semantics."""
        if self._gesture_fallback_logged:
            return
        self._gesture_fallback_logged = True
        logger.info(
            "Shortcut %r is a key combo; hold_or_double_tap falls back to "
            "push-to-talk semantics (hold to talk, release to stop)",
            self._shortcut,
        )

    def _ensure_gesture(self) -> HoldOrDoubleTapDetector:
        """Create the detector on first use with lazily-read callbacks."""
        if self._gesture is None:
            self._gesture = HoldOrDoubleTapDetector(
                self._gesture_hold_start,
                self._gesture_hold_end,
                self._gesture_hands_free_start,
                self._gesture_hands_free_end,
            )
        return self._gesture

    def _gesture_hold_start(self) -> None:
        callback = self.key_press_callback
        if callback is not None:
            logger.debug("Hold-to-talk press (%s)", self._shortcut)
            callback()

    def _gesture_hold_end(self) -> None:
        callback = self.key_release_callback or self._gesture_stop_callback
        if callback is not None:
            logger.debug("Hold-to-talk release (%s)", self._shortcut)
            callback()

    def _gesture_hands_free_start(self) -> None:
        callback = self.hands_free_start_callback
        if callback is None:
            logger.warning("No hands-free start callback registered")
            return
        logger.debug("Hands-free dictation latched (%s)", self._shortcut)
        callback()

    def _gesture_hands_free_end(self) -> None:
        callback = (
            self.hands_free_stop_callback
            or self.key_release_callback
            or self._gesture_stop_callback
        )
        if callback is None:
            logger.warning("No hands-free stop callback registered")
            return
        logger.debug("Hands-free dictation stopped (%s)", self._shortcut)
        callback()

    def _handle_gesture_press(self, source: object) -> bool:
        """Feed a press to the detector. Returns True when it was consumed."""
        # A stopped listener keeps delivering events until its backend is fully
        # joined; ignoring them stops a detector being recreated after stop().
        if not self.active or not self.hold_or_double_tap_active:
            return False
        self._ensure_gesture().press(source)
        return True

    def _handle_gesture_release(self, source: object) -> bool:
        """Feed a release to the detector. Returns True when it was consumed."""
        if not self.active or self._gesture is None or not self.hold_or_double_tap_active:
            return False
        self._gesture.release(source)
        return True

    def _reset_gesture(self, *, stop_session: bool = False) -> None:
        """Cancel timers and reset the detector, optionally stopping dictation."""
        if self._gesture is not None:
            self._gesture.reset(stop_session=stop_session)

    def abort_gesture(self) -> None:
        """Drop the in-progress gesture without ending a live session.

        Called when the action a gesture asked for was refused (for example a
        hands-free latch on a session another shortcut owns). Without this the
        half-finished gesture would turn the next press into its second half.
        The held key is remembered, so its release is ignored.
        """
        if self._gesture is not None:
            self._gesture.abort()

    def close_gesture(self) -> None:
        """Stop the detector's worker thread and drop it.

        A backend that is stopped and discarded must not leave the callback
        worker waiting forever; per-language listeners are rebuilt whenever the
        shortcut configuration changes.
        """
        gesture = self._gesture
        self._gesture = None
        if gesture is not None:
            gesture.close()

    def notify_recognition_stopped(self, is_recording: Callable[[], bool] = lambda: False) -> None:
        """Resync after recording stopped outside the shortcut.

        The tray calls this on IDLE/ERROR transitions. A latched or mid-tap
        gesture must not survive the session it belonged to, or the next
        press would be read as the second half of the old gesture.
        """
        if self._gesture is not None:
            self._gesture.resync(is_recording)

    def register_hands_free_callbacks(
        self,
        start: Optional[Callback],
        stop: Optional[Callback] = None,
    ) -> None:
        """Register the hands-free start/stop callbacks (hold_or_double_tap)."""
        self.hands_free_start_callback = start
        self.hands_free_stop_callback = stop

    def register_toggle_callback(self, callback: Optional[Callback]) -> None:
        """
        Register a callback for the double-tap shortcut.

        Args:
            callback: Function to call when double-tap is detected
        """
        self.double_tap_callback = callback

    def register_press_callback(self, callback: Optional[Callback]) -> None:
        """
        Register a callback for key press events (push-to-talk mode).

        Args:
            callback: Function to call when the shortcut key is pressed
        """
        self.key_press_callback = callback

    def register_release_callback(self, callback: Optional[Callback]) -> None:
        """
        Register a callback for key release events (push-to-talk mode).

        Args:
            callback: Function to call when the shortcut key is released
        """
        self.key_release_callback = callback
        if callback is not None:
            self._gesture_stop_callback = callback
