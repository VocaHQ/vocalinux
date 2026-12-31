"""Tests for the Plasma Wayland keycode plan used by the RemoteDesktop portal."""

from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence, Tuple
from unittest.mock import MagicMock

import pytest

from vocalinux.text_injection import portal_keymap as pk
from vocalinux.text_injection.portal_keymap import (
    GdkKeymapWatcher,
    KeymapSnapshot,
    build_snapshot,
    plan_text,
)

# XKB keysyms used by the fake keymaps.
SHIFT_L = 0xFFE1
LEVEL3 = 0xFE03
MULTI_KEY = 0xFF20
RETURN = 0xFF0D
TAB = 0xFF09
DEAD_ACUTE = 0xFE51
KP_DIVIDE = 0xFFAF
ZABOVEDOT = 0x1BF  # legacy Latin-2 keysym for "ż"
ZABOVEDOT_UPPER = 0x1AF

# Legacy keysyms that do not equal their codepoint.
_LEGACY_UNICODE = {
    ZABOVEDOT: 0x17C,
    ZABOVEDOT_UPPER: 0x17B,
    0x6CA: 0x439,  # Cyrillic_shorti "й"
    RETURN: 0x0D,
    TAB: 0x09,
    KP_DIVIDE: 0x2F,
    DEAD_ACUTE: 0xB4,  # GTK maps some dead keys to their spacing form
}


def _keyval_to_unicode(keyval: int) -> int:
    if keyval in _LEGACY_UNICODE:
        return _LEGACY_UNICODE[keyval]
    if 0x20 <= keyval <= 0xFF:
        return keyval
    if keyval & 0xFF000000 == 0x01000000:
        return keyval & 0xFFFFFF
    return 0


# evdev key -> levels, XKB code = evdev + 8.
Group = Dict[int, Sequence[int]]

US: Group = {
    42: [SHIFT_L],
    100: [LEVEL3],
    30: [ord("a"), ord("A")],
    44: [ord("z"), ord("Z")],
    16: [ord("q"), ord("Q")],
    2: [ord("1"), ord("!")],
    53: [ord("/"), ord("?")],
    57: [ord(" ")],
    28: [RETURN],
    15: [TAB],
    98: [KP_DIVIDE],
}

PL = dict(US)
PL[44] = [ord("z"), ord("Z"), ZABOVEDOT, ZABOVEDOT_UPPER]
PL[16] = [ord("q"), ord("Q"), ord("@")]  # only to exercise Level3 without Shift


def _translator(
    groups: List[Group],
) -> Any:
    """translate(xkb_keycode, state, group) -> (keyval, effective_group) like Gdk."""

    def translate(keycode: int, state: int, group: int) -> Optional[Tuple[int, int]]:
        evdev = keycode - 8
        effective = group if group < len(groups) else 0
        levels = groups[effective].get(evdev)
        if levels is None and effective != 0:
            effective = 0
            levels = groups[0].get(evdev)
        if levels is None:
            return None
        level = (1 if state & pk.SHIFT_MASK else 0) + (2 if state & pk.LEVEL3_MASK else 0)
        if level >= len(levels):
            level &= 1
        if level >= len(levels):
            level = 0
        return levels[level], effective

    return translate


def _snapshot(*groups: Group) -> KeymapSnapshot:
    snapshot = build_snapshot(_translator(list(groups)), _keyval_to_unicode)
    assert snapshot is not None
    return snapshot


class TestBuildSnapshot:
    def test_shift_level_uses_real_shift_key(self) -> None:
        snap = _snapshot(US)
        assert plan_text(snap, "aA!?", None) == [(30, ()), (30, (42,)), (2, (42,)), (53, (42,))]

    def test_altgr_and_shift_altgr(self) -> None:
        snap = _snapshot(PL)
        assert plan_text(snap, "żŻ@", None) == [(44, (100,)), (44, (42, 100)), (16, (100,))]

    def test_fewest_modifiers_wins(self) -> None:
        # "z" exists at level 0; a level 3 copy elsewhere must not be used.
        other = dict(PL)
        other[45] = [ord("x"), ord("X"), ord("z")]
        assert plan_text(_snapshot(other), "z", None) == [(44, ())]

    def test_newline_tab_and_space(self) -> None:
        assert plan_text(_snapshot(US), "\n\t ", None) == [(28, ()), (15, ()), (57, ())]

    def test_carriage_return_and_control_chars_have_no_step(self) -> None:
        assert plan_text(_snapshot(US), "\r\x01", None) == [None, None]

    def test_unreachable_char_falls_back(self) -> None:
        assert plan_text(_snapshot(US), "ż€", None) == [None, None]

    def test_keypad_keys_are_not_used(self) -> None:
        no_slash = dict(US)
        del no_slash[53]
        assert plan_text(_snapshot(no_slash), "/", None) == [None]

    def test_dead_keys_are_never_planned(self) -> None:
        intl = dict(US)
        intl[40] = [DEAD_ACUTE, ord('"')]
        assert plan_text(_snapshot(intl), "´á'", None) == [None, None, None]

    def test_remapped_right_alt_is_not_used_as_altgr(self) -> None:
        compose = dict(PL)
        compose[100] = [MULTI_KEY]
        snap = _snapshot(compose)
        assert snap.level3 is None
        assert plan_text(snap, "żz", None) == [None, (44, ())]

    def test_other_level3_key_when_right_alt_is_compose(self) -> None:
        compose = dict(PL)
        compose[100] = [MULTI_KEY]
        compose[86] = [LEVEL3]  # lv3:lsgt_switch
        assert plan_text(_snapshot(compose), "ż", None) == [(44, (86,))]

    def test_right_alt_preferred_over_other_level3_keys(self) -> None:
        both = dict(PL)
        both[86] = [LEVEL3]
        assert plan_text(_snapshot(both), "ż", None) == [(44, (100,))]

    def test_no_shift_key_means_no_shifted_steps(self) -> None:
        no_shift = dict(US)
        del no_shift[42]
        assert plan_text(_snapshot(no_shift), "aA", None) == [(30, ()), None]

    def test_empty_keymap_has_no_snapshot(self) -> None:
        assert build_snapshot(_translator([{}]), _keyval_to_unicode) is None

    def test_modifier_masks_are_gdk_shift_and_mod5(self) -> None:
        # Passed to Gdk.Keymap.translate_keyboard_state: GDK_SHIFT_MASK, GDK_MOD5_MASK.
        assert (pk.SHIFT_MASK, pk.LEVEL3_MASK) == (0x1, 0x80)


RU: Group = {
    16: [0x6CA, 0x6EA],  # й Й
    30: [0x6C6, 0x6E6],  # ф Ф
    57: [ord(" ")],
    2: [ord("1"), ord("!")],
}


class TestGroups:
    def test_group_count_from_effective_group(self) -> None:
        assert len(_snapshot(US, RU).groups) == 2
        assert len(_snapshot(US).groups) == 1

    def test_valid_index_selects_its_group(self) -> None:
        snap = _snapshot(US, RU)
        assert plan_text(snap, "qй", 0) == [(16, ()), None]
        assert plan_text(snap, "qй", 1) == [None, (16, ())]

    def test_without_index_only_identical_steps_survive(self) -> None:
        snap = _snapshot(US, RU)
        # "q"/"й" differ between groups; space and "!" are the same key in both.
        assert plan_text(snap, "qй !", None) == [None, None, (57, ()), (2, (42,))]

    def test_out_of_range_index_is_treated_as_unknown(self) -> None:
        snap = _snapshot(US, RU)
        assert plan_text(snap, "q ", 5) == plan_text(snap, "q ", None)
        assert plan_text(snap, "q ", -1) == plan_text(snap, "q ", None)
        # A negative index must not pick a group by Python indexing.
        assert plan_text(snap, "й", -1) == [None]

    def test_modifier_key_must_be_that_modifier_in_every_group(self) -> None:
        # Left Shift is remapped in the second group; only Right Shift is safe.
        us = dict(US)
        us[54] = [0xFFE2]
        ru = dict(RU)
        ru[42] = [ord("<"), ord(">")]
        ru[54] = [0xFFE2]
        assert _snapshot(us, ru).shift == 54


# ---------------------------------------------------------------------------
# Gdk adapter against fakes.
# ---------------------------------------------------------------------------


class _FakeKeymap:
    def __init__(self, groups: List[Group]) -> None:
        self.groups = groups
        self.handlers: Dict[int, Any] = {}
        self.disconnected: List[int] = []

    def translate_keyboard_state(self, keycode: int, state: int, group: int) -> Tuple[Any, ...]:
        result = _translator(self.groups)(keycode, state, group)
        if result is None:
            return (False, 0, 0, 0, 0)
        return (True, result[0], result[1], 0, 0)

    def connect(self, signal: str, callback: Any) -> int:
        assert signal == "keys-changed"
        handler = len(self.handlers) + 1
        self.handlers[handler] = callback
        return handler

    def disconnect(self, handler: int) -> None:
        self.disconnected.append(handler)
        self.handlers.pop(handler)

    def emit_keys_changed(self) -> None:
        for callback in list(self.handlers.values()):
            callback(self)


def _fake_gi(keymap: _FakeKeymap, display_type: str = "GdkWaylandDisplay") -> Tuple[Any, Any]:
    display = SimpleNamespace(__gtype__=SimpleNamespace(name=display_type))
    gdk = SimpleNamespace(
        Display=SimpleNamespace(get_default=lambda: display),
        Keymap=SimpleNamespace(get_for_display=lambda d: keymap),
        keyval_to_unicode=_keyval_to_unicode,
    )
    glib = MagicMock()
    return gdk, glib


class TestGdkKeymapWatcher:
    def test_attach_runs_from_gtk_idle_and_publishes_snapshot(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        keymap = _FakeKeymap([US])
        gdk, glib = _fake_gi(keymap)
        monkeypatch.setattr(pk, "_load_gi", lambda: (gdk, glib))
        watcher = GdkKeymapWatcher()
        watcher.start()
        assert watcher.snapshot is None  # nothing on the caller's thread
        glib.idle_add.assert_called_once()
        callback = glib.idle_add.call_args[0][0]
        assert callback() is False  # one-shot idle
        assert watcher.snapshot is not None
        assert plan_text(watcher.snapshot, "A", None) == [(30, (42,))]

    def test_keys_changed_swaps_snapshot(self, monkeypatch: pytest.MonkeyPatch) -> None:
        keymap = _FakeKeymap([US])
        gdk, glib = _fake_gi(keymap)
        monkeypatch.setattr(pk, "_load_gi", lambda: (gdk, glib))
        watcher = GdkKeymapWatcher()
        watcher.start()
        glib.idle_add.call_args[0][0]()
        first = watcher.snapshot
        assert first is not None
        assert plan_text(first, "ż", None) == [None]

        keymap.groups = [PL]
        keymap.emit_keys_changed()

        assert watcher.snapshot is not first
        assert plan_text(watcher.snapshot, "ż", None) == [(44, (100,))]
        assert plan_text(first, "ż", None) == [None]  # old snapshot unchanged

    def test_kwin_transient_one_key_keymap_keeps_previous_snapshot(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # KWin swaps in a one-key keymap (F24 = the keysym) to type a character
        # outside the layout, then restores the user's map; GTK sees both.
        keymap = _FakeKeymap([PL])
        gdk, glib = _fake_gi(keymap)
        monkeypatch.setattr(pk, "_load_gi", lambda: (gdk, glib))
        watcher = GdkKeymapWatcher()
        watcher.start()
        glib.idle_add.call_args[0][0]()
        real = watcher.snapshot

        keymap.groups = [{194 - 8: [0x01000000 | 0x20AC]}]
        keymap.emit_keys_changed()
        assert watcher.snapshot is real
        assert plan_text(watcher.snapshot, "€ż", None) == [None, (44, (100,))]

        keymap.groups = [US]
        keymap.emit_keys_changed()
        assert watcher.snapshot is not real
        assert plan_text(watcher.snapshot, "ż", None) == [None]

    def test_non_wayland_display_gets_no_snapshot(self, monkeypatch: pytest.MonkeyPatch) -> None:
        keymap = _FakeKeymap([US])
        gdk, glib = _fake_gi(keymap, display_type="GdkX11Display")
        monkeypatch.setattr(pk, "_load_gi", lambda: (gdk, glib))
        watcher = GdkKeymapWatcher()
        watcher.start()
        glib.idle_add.call_args[0][0]()
        assert watcher.snapshot is None
        assert keymap.handlers == {}

    def test_stop_disconnects_and_clears(self, monkeypatch: pytest.MonkeyPatch) -> None:
        keymap = _FakeKeymap([US])
        gdk, glib = _fake_gi(keymap)
        monkeypatch.setattr(pk, "_load_gi", lambda: (gdk, glib))
        watcher = GdkKeymapWatcher()
        watcher.start()
        glib.idle_add.call_args[0][0]()
        watcher.stop()
        assert keymap.disconnected == [1]
        assert watcher.snapshot is None

    def test_stop_before_idle_prevents_attach(self, monkeypatch: pytest.MonkeyPatch) -> None:
        keymap = _FakeKeymap([US])
        gdk, glib = _fake_gi(keymap)
        monkeypatch.setattr(pk, "_load_gi", lambda: (gdk, glib))
        watcher = GdkKeymapWatcher()
        watcher.start()
        watcher.stop()
        glib.idle_add.call_args[0][0]()
        assert watcher.snapshot is None
        assert keymap.handlers == {}

    def test_failed_rebuild_drops_the_stale_snapshot(self, monkeypatch: pytest.MonkeyPatch) -> None:
        keymap = _FakeKeymap([US])
        gdk, glib = _fake_gi(keymap)
        monkeypatch.setattr(pk, "_load_gi", lambda: (gdk, glib))
        watcher = GdkKeymapWatcher()
        watcher.start()
        glib.idle_add.call_args[0][0]()
        assert watcher.snapshot is not None

        def _broken(*_args: Any) -> Tuple[Any, ...]:
            raise RuntimeError("keymap gone")

        monkeypatch.setattr(keymap, "translate_keyboard_state", _broken)
        keymap.emit_keys_changed()
        # An old layout would type wrong characters; keysyms are the safe fallback.
        assert watcher.snapshot is None

    def test_stop_during_rebuild_publishes_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        keymap = _FakeKeymap([US])
        gdk, glib = _fake_gi(keymap)
        monkeypatch.setattr(pk, "_load_gi", lambda: (gdk, glib))
        watcher = GdkKeymapWatcher()
        watcher.start()
        glib.idle_add.call_args[0][0]()
        translate = keymap.translate_keyboard_state

        def _stop_mid_rebuild(*args: Any) -> Tuple[Any, ...]:
            if not watcher._stopped:
                watcher.stop()
            return translate(*args)

        monkeypatch.setattr(keymap, "translate_keyboard_state", _stop_mid_rebuild)
        keymap.emit_keys_changed()
        assert watcher.snapshot is None

    def test_missing_gi_leaves_watcher_inert(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _boom() -> Tuple[Any, Any]:
            raise ImportError("no gi")

        monkeypatch.setattr(pk, "_load_gi", _boom)
        watcher = GdkKeymapWatcher()
        watcher.start()
        watcher.stop()
        assert watcher.snapshot is None
