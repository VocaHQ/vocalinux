"""
Tests for the floating dictation overlay.

Drives the shipped DictationOverlayController (and config helpers) so
LISTENING/PROCESSING show the cue and IDLE/ERROR/disabled hide it.

Important: these tests must not import real GTK / tray_indicator into
sys.modules — that breaks later tests that mock gi (see CI isolation).
"""

import importlib
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from vocalinux.common_types import RecognitionState
from vocalinux.ui.config_manager import DEFAULT_CONFIG, ConfigManager
from vocalinux.ui.dictation_overlay import (
    MODE_LISTENING,
    MODE_PROCESSING,
    DictationOverlay,
    DictationOverlayController,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _ensure_test_config_dir(path: str):
    parent_dir = os.path.dirname(path)
    if not os.path.exists(parent_dir):
        os.mkdir(parent_dir)
    if not os.path.exists(path):
        os.mkdir(path)


def _overlay_without_gtk(enabled: bool = True) -> DictationOverlay:
    """
    Build DictationOverlay without initializing a real GTK window.

    Patches window construction so tests never load gi.repository (which
    would pollute the process for later gi-mocked tests).
    """
    with patch.object(
        DictationOverlay,
        "_init_gtk_window",
        side_effect=RuntimeError("gtk disabled in unit tests"),
    ):
        return DictationOverlay(enabled=enabled)


class TestDictationOverlayController(unittest.TestCase):
    """Unit tests for the pure overlay visibility controller."""

    def test_default_hidden_when_idle(self):
        ctrl = DictationOverlayController(enabled=True)
        self.assertEqual(ctrl.state, RecognitionState.IDLE)
        self.assertFalse(ctrl.visible)
        self.assertIsNone(ctrl.mode)

    def test_listening_shows_listening_mode(self):
        ctrl = DictationOverlayController(enabled=True)
        ctrl.set_state(RecognitionState.LISTENING)
        self.assertTrue(ctrl.visible)
        self.assertEqual(ctrl.mode, MODE_LISTENING)

    def test_processing_shows_processing_mode(self):
        ctrl = DictationOverlayController(enabled=True)
        ctrl.set_state(RecognitionState.PROCESSING)
        self.assertTrue(ctrl.visible)
        self.assertEqual(ctrl.mode, MODE_PROCESSING)

    def test_idle_hides_after_listening(self):
        ctrl = DictationOverlayController(enabled=True)
        ctrl.set_state(RecognitionState.LISTENING)
        self.assertTrue(ctrl.visible)
        ctrl.set_state(RecognitionState.IDLE)
        self.assertFalse(ctrl.visible)
        self.assertIsNone(ctrl.mode)

    def test_error_hides_overlay(self):
        ctrl = DictationOverlayController(enabled=True)
        ctrl.set_state(RecognitionState.LISTENING)
        ctrl.set_state(RecognitionState.ERROR)
        self.assertFalse(ctrl.visible)
        self.assertIsNone(ctrl.mode)

    def test_disabled_keeps_hidden_while_listening(self):
        ctrl = DictationOverlayController(enabled=False)
        ctrl.set_state(RecognitionState.LISTENING)
        self.assertFalse(ctrl.visible)
        self.assertIsNone(ctrl.mode)

    def test_disable_while_listening_hides(self):
        ctrl = DictationOverlayController(enabled=True)
        ctrl.set_state(RecognitionState.LISTENING)
        self.assertTrue(ctrl.visible)
        ctrl.set_enabled(False)
        self.assertFalse(ctrl.visible)
        self.assertIsNone(ctrl.mode)

    def test_enable_while_listening_shows(self):
        ctrl = DictationOverlayController(enabled=False)
        ctrl.set_state(RecognitionState.LISTENING)
        self.assertFalse(ctrl.visible)
        ctrl.set_enabled(True)
        self.assertTrue(ctrl.visible)
        self.assertEqual(ctrl.mode, MODE_LISTENING)

    def test_full_state_cycle_matches_tray_semantics(self):
        """Same RecognitionState path as the tray: idle → listen → process → idle."""
        ctrl = DictationOverlayController(enabled=True)
        transitions = [
            (RecognitionState.IDLE, False, None),
            (RecognitionState.LISTENING, True, MODE_LISTENING),
            (RecognitionState.PROCESSING, True, MODE_PROCESSING),
            (RecognitionState.IDLE, False, None),
            (RecognitionState.ERROR, False, None),
        ]
        for state, expect_visible, expect_mode in transitions:
            ctrl.set_state(state)
            self.assertEqual(
                ctrl.visible,
                expect_visible,
                f"visible mismatch for {state}",
            )
            self.assertEqual(ctrl.mode, expect_mode, f"mode mismatch for {state}")


class TestOverlayConfig(unittest.TestCase):
    """ConfigManager helpers for the show_overlay preference."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.temp_config_dir = os.path.join(self.temp_dir.name, ".config/vocalinux")
        _ensure_test_config_dir(self.temp_config_dir)
        self.temp_config_file = os.path.join(self.temp_config_dir, "config.json")

        self.config_dir_patcher = patch(
            "vocalinux.ui.config_manager.CONFIG_DIR", self.temp_config_dir
        )
        self.config_file_patcher = patch(
            "vocalinux.ui.config_manager.CONFIG_FILE", self.temp_config_file
        )
        self.makedirs_patcher = patch(
            "vocalinux.ui.config_manager.os.makedirs",
            side_effect=lambda path, exist_ok=True: _ensure_test_config_dir(path),
        )
        self.config_dir_patcher.start()
        self.config_file_patcher.start()
        self.makedirs_patcher.start()
        _ensure_test_config_dir(self.temp_config_dir)

    def tearDown(self):
        self.config_dir_patcher.stop()
        self.config_file_patcher.stop()
        self.makedirs_patcher.stop()
        self.temp_dir.cleanup()

    def test_default_overlay_enabled(self):
        self.assertTrue(DEFAULT_CONFIG["ui"]["show_overlay"])
        cm = ConfigManager()
        self.assertTrue(cm.is_overlay_enabled())

    def test_set_overlay_disabled_persists(self):
        cm = ConfigManager()
        cm.set_overlay_enabled(False)
        self.assertFalse(cm.is_overlay_enabled())
        cm.save_config()

        cm2 = ConfigManager()
        self.assertFalse(cm2.is_overlay_enabled())

    def test_set_overlay_enabled_true(self):
        cm = ConfigManager()
        cm.set_overlay_enabled(False)
        cm.set_overlay_enabled(True)
        self.assertTrue(cm.is_overlay_enabled())


class TestDictationOverlayFacade(unittest.TestCase):
    """
    Drive the shipped DictationOverlay API (real controller path).

    Window construction is patched out so these tests never load GTK.
    """

    def test_on_recognition_state_drives_controller(self):
        overlay = _overlay_without_gtk(enabled=True)
        try:
            overlay.on_recognition_state(RecognitionState.LISTENING)
            self.assertTrue(overlay.controller.visible)
            self.assertEqual(overlay.controller.mode, MODE_LISTENING)

            overlay.on_recognition_state(RecognitionState.PROCESSING)
            self.assertTrue(overlay.controller.visible)
            self.assertEqual(overlay.controller.mode, MODE_PROCESSING)

            overlay.on_recognition_state(RecognitionState.IDLE)
            self.assertFalse(overlay.controller.visible)

            overlay.on_recognition_state(RecognitionState.LISTENING)
            overlay.on_recognition_state(RecognitionState.ERROR)
            self.assertFalse(overlay.controller.visible)
        finally:
            overlay.destroy()

    def test_disabled_overlay_stays_hidden_on_listening(self):
        overlay = _overlay_without_gtk(enabled=False)
        try:
            overlay.on_recognition_state(RecognitionState.LISTENING)
            self.assertFalse(overlay.controller.visible)
            self.assertIsNone(overlay.controller.mode)
        finally:
            overlay.destroy()

    def test_set_enabled_false_hides_while_listening(self):
        overlay = _overlay_without_gtk(enabled=True)
        try:
            overlay.on_recognition_state(RecognitionState.LISTENING)
            self.assertTrue(overlay.controller.visible)
            overlay.set_enabled(False)
            self.assertFalse(overlay.controller.visible)
        finally:
            overlay.destroy()

    def test_gtk_init_failure_keeps_controller_usable(self):
        """If the display/GTK is unavailable, controller still tracks state."""
        overlay = _overlay_without_gtk(enabled=True)
        self.assertFalse(overlay._gtk_ready)
        overlay.on_recognition_state(RecognitionState.LISTENING)
        self.assertTrue(overlay.controller.visible)
        overlay.destroy()


class TestOverlayWithMockedGtkWindow(unittest.TestCase):
    """
    Exercise DictationOverlay sync path when a mock window is attached,
    proving show/hide follows the real controller without a compositor.
    """

    def _mock_window_overlay(self, enabled: bool = True) -> tuple[DictationOverlay, MagicMock]:
        overlay = _overlay_without_gtk(enabled=enabled)
        mock_window = MagicMock()
        mock_window.get_visible.return_value = False
        overlay._window = mock_window
        overlay._gtk_ready = True
        overlay._GLib = MagicMock()
        overlay._GLib.timeout_add.return_value = 42
        overlay._drawing_area = MagicMock()
        return overlay, mock_window

    def test_prewarm_maps_wayland_fallback_transparently_without_animation(self) -> None:
        overlay, mock_window = self._mock_window_overlay()
        overlay._use_layer_shell = False

        with (
            patch.object(overlay, "_display_is_wayland", return_value=True),
            patch("vocalinux.ui.dictation_overlay._is_kde_session", return_value=False),
            patch.object(overlay, "_layout_bottom_strip"),
        ):
            self.assertFalse(overlay.prewarm())

        mock_window.show_all.assert_called_once()
        mock_window.set_opacity.assert_called_with(0.0)
        mock_window.set_accept_focus.assert_called_with(False)
        mock_window.set_can_focus.assert_called_with(False)
        mock_window.set_focus_on_map.assert_called_with(False)
        self.assertIsNone(overlay._anim_id)
        overlay._window = None
        overlay.destroy()

    def test_prewarmed_window_is_not_remapped_for_recording(self) -> None:
        overlay, mock_window = self._mock_window_overlay()
        overlay._use_layer_shell = False
        mock_window.is_composited.return_value = True

        with (
            patch.object(overlay, "_display_is_wayland", return_value=True),
            patch("vocalinux.ui.dictation_overlay._is_kde_session", return_value=False),
            patch.object(overlay, "_layout_bottom_strip"),
        ):
            overlay.prewarm()
            mock_window.get_visible.return_value = True
            overlay.on_recognition_state(RecognitionState.LISTENING)

            mock_window.show_all.assert_called_once()
            mock_window.set_opacity.assert_called_with(1.0)

            overlay.on_recognition_state(RecognitionState.IDLE)

        mock_window.show_all.assert_called_once()
        mock_window.hide.assert_not_called()
        overlay._window = None
        overlay._anim_id = None
        overlay.destroy()

    def test_prewarm_is_noop_when_any_gate_blocks_it(self) -> None:
        cases = (
            ("X11", False, False, True, True, False, False),
            ("layer shell", True, True, True, True, False, False),
            ("disabled", True, False, False, True, False, False),
            ("already visible", True, False, True, True, True, False),
            ("GTK unavailable", True, False, True, False, False, False),
            ("KDE Wayland without layer shell", True, False, True, True, False, True),
        )
        for name, wayland, layer_shell, enabled, gtk_ready, visible, kde in cases:
            with self.subTest(name=name):
                overlay, mock_window = self._mock_window_overlay(enabled=enabled)
                overlay._use_layer_shell = layer_shell
                overlay._gtk_ready = gtk_ready
                mock_window.get_visible.return_value = visible

                with (
                    patch.object(overlay, "_display_is_wayland", return_value=wayland),
                    patch("vocalinux.ui.dictation_overlay._is_kde_session", return_value=kde),
                ):
                    self.assertFalse(overlay.prewarm())

                mock_window.show_all.assert_not_called()
                mock_window.set_opacity.assert_not_called()
                overlay._window = None
                overlay.destroy()

    def test_sync_never_maps_and_hides_visible_window_on_kde_wayland_without_layer_shell(
        self,
    ) -> None:
        """KDE Wayland without layer shell never maps a plain toplevel (#1030, #1060)."""
        overlay, mock_window = self._mock_window_overlay(enabled=True)
        overlay._use_layer_shell = False

        with (
            patch.object(overlay, "_display_is_wayland", return_value=True),
            patch("vocalinux.ui.dictation_overlay._is_kde_session", return_value=True),
        ):
            overlay.on_recognition_state(RecognitionState.LISTENING)
            mock_window.show_all.assert_not_called()
            self.assertIsNone(overlay._anim_id)

            mock_window.get_visible.return_value = True
            overlay._anim_id = 42
            overlay.on_recognition_state(RecognitionState.PROCESSING)
            mock_window.hide.assert_called_once()
            self.assertIsNone(overlay._anim_id)

        overlay._window = None
        overlay.destroy()

    def test_display_is_wayland_without_gdk_attribute(self) -> None:
        """_display_is_wayland returns False safely before GTK initializes _Gdk."""
        overlay = _overlay_without_gtk()
        self.assertFalse(overlay._display_is_wayland())
        overlay.destroy()

    def test_display_is_wayland_for_wayland_gtype(self) -> None:
        overlay = _overlay_without_gtk()
        overlay._Gdk = MagicMock()
        overlay._Gdk.Display.get_default.return_value = SimpleNamespace(
            __gtype__=SimpleNamespace(name="GdkWaylandDisplay")
        )

        self.assertTrue(overlay._display_is_wayland())
        overlay.destroy()

    def test_display_is_not_wayland_for_x11_gtype(self) -> None:
        overlay = _overlay_without_gtk()
        overlay._Gdk = MagicMock()
        overlay._Gdk.Display.get_default.return_value = SimpleNamespace(
            __gtype__=SimpleNamespace(name="GdkX11Display")
        )

        self.assertFalse(overlay._display_is_wayland())
        overlay.destroy()

    def test_display_is_not_wayland_without_default_display(self) -> None:
        overlay = _overlay_without_gtk()
        overlay._Gdk = MagicMock()
        overlay._Gdk.Display.get_default.return_value = None

        self.assertFalse(overlay._display_is_wayland())
        overlay.destroy()

    def test_display_is_not_wayland_without_gtype(self) -> None:
        overlay = _overlay_without_gtk()
        overlay._Gdk = MagicMock()
        overlay._Gdk.Display.get_default.return_value = SimpleNamespace()

        self.assertFalse(overlay._display_is_wayland())
        overlay.destroy()

    def test_prewarm_returns_false_when_gtk_is_unavailable(self) -> None:
        overlay = _overlay_without_gtk()
        self.assertFalse(overlay.prewarm())
        overlay.destroy()

    def test_set_enabled_prewarm_only_when_enabled(self) -> None:
        overlay = _overlay_without_gtk()
        with patch.object(overlay, "prewarm") as mock_prewarm:
            overlay.set_enabled(False)
            mock_prewarm.assert_not_called()

            overlay.set_enabled(True)
            mock_prewarm.assert_called_once_with()
        overlay.destroy()

    def test_close_request_keeps_overlay_window(self) -> None:
        """A close from GNOME's dock must not destroy the prewarmed window (#1010)."""
        overlay, mock_window = self._mock_window_overlay()

        self.assertTrue(overlay._on_delete_event(mock_window, MagicMock()))

        mock_window.destroy.assert_not_called()
        mock_window.hide.assert_not_called()
        overlay._window = None
        overlay.destroy()

    def test_dock_quit_runs_close_request_callback(self) -> None:
        """Quit from GNOME's dock closes the overlay toplevel; it must quit the app (#1028)."""
        on_close = MagicMock()
        with patch.object(
            DictationOverlay,
            "_init_gtk_window",
            side_effect=RuntimeError("gtk disabled in unit tests"),
        ):
            overlay = DictationOverlay(enabled=True, on_close_request=on_close)
        mock_window = MagicMock()
        overlay._window = mock_window
        overlay._gtk_ready = True
        overlay._GLib = MagicMock()

        # The window is still kept alive (#1010), but the request is forwarded.
        self.assertTrue(overlay._on_delete_event(mock_window, MagicMock()))
        mock_window.destroy.assert_not_called()
        overlay._GLib.idle_add.assert_called_once()
        on_close.assert_not_called()

        # A second close (the dock closes every window) is not queued twice.
        self.assertTrue(overlay._on_delete_event(mock_window, MagicMock()))
        overlay._GLib.idle_add.assert_called_once()

        scheduled = overlay._GLib.idle_add.call_args.args[0]
        self.assertFalse(scheduled())
        on_close.assert_called_once_with()
        overlay._window = None
        overlay.destroy()

    def test_queued_close_request_is_dropped_once_overlay_is_destroyed(self) -> None:
        """A dock close queued while the app is already quitting must not quit again."""
        on_close = MagicMock()
        with patch.object(
            DictationOverlay,
            "_init_gtk_window",
            side_effect=RuntimeError("gtk disabled in unit tests"),
        ):
            overlay = DictationOverlay(enabled=True, on_close_request=on_close)
        mock_window = MagicMock()
        overlay._window = mock_window
        overlay._gtk_ready = True
        overlay._GLib = MagicMock()

        overlay._on_delete_event(mock_window, MagicMock())
        scheduled = overlay._GLib.idle_add.call_args.args[0]

        # Tray Quit (or SIGTERM) tears the overlay down before the idle runs.
        overlay.destroy()
        self.assertFalse(scheduled())
        on_close.assert_not_called()

    def test_close_request_without_callback_schedules_nothing(self) -> None:
        overlay, mock_window = self._mock_window_overlay()

        self.assertTrue(overlay._on_delete_event(mock_window, MagicMock()))

        overlay._GLib.idle_add.assert_not_called()
        overlay._window = None
        overlay.destroy()

    def test_close_request_on_kde_wayland_without_layer_shell_hides_without_quitting(self) -> None:
        """Closing an unexpected KDE Wayland fallback window must not quit the app (#1060)."""
        on_close = MagicMock()
        with patch.object(
            DictationOverlay,
            "_init_gtk_window",
            side_effect=RuntimeError("gtk disabled in unit tests"),
        ):
            overlay = DictationOverlay(enabled=True, on_close_request=on_close)
        mock_window = MagicMock()
        mock_window.get_visible.return_value = True
        overlay._window = mock_window
        overlay._gtk_ready = True
        overlay._use_layer_shell = False
        overlay._GLib = MagicMock()

        with (
            patch.object(overlay, "_display_is_wayland", return_value=True),
            patch("vocalinux.ui.dictation_overlay._is_kde_session", return_value=True),
        ):
            self.assertTrue(overlay._on_delete_event(mock_window, MagicMock()))

        mock_window.hide.assert_called_once()
        mock_window.destroy.assert_not_called()
        overlay._GLib.idle_add.assert_not_called()
        on_close.assert_not_called()
        overlay._window = None
        overlay.destroy()

    def test_disabling_unmaps_prewarmed_window(self) -> None:
        """Turning the overlay off removes the transparent window from the dock (#1010)."""
        overlay, mock_window = self._mock_window_overlay()
        overlay._use_layer_shell = False
        mock_window.is_composited.return_value = True

        with (
            patch.object(overlay, "_display_is_wayland", return_value=True),
            patch("vocalinux.ui.dictation_overlay._is_kde_session", return_value=False),
            patch.object(overlay, "_layout_bottom_strip"),
        ):
            overlay.prewarm()
            mock_window.get_visible.return_value = True

            overlay.set_enabled(False)
            mock_window.hide.assert_called_once()

            mock_window.get_visible.return_value = False
            overlay.set_enabled(True)

        self.assertEqual(mock_window.show_all.call_count, 2)
        mock_window.set_opacity.assert_called_with(0.0)
        overlay._window = None
        overlay.destroy()

    def test_idle_keeps_enabled_window_mapped_when_composited(self) -> None:
        overlay, mock_window = self._mock_window_overlay()
        mock_window.get_visible.return_value = True
        mock_window.is_composited.return_value = True

        with patch.object(overlay, "_display_is_wayland", return_value=True):
            overlay.on_recognition_state(RecognitionState.IDLE)

        mock_window.hide.assert_not_called()
        mock_window.set_opacity.assert_called_with(0.0)
        overlay._drawing_area.queue_draw.assert_called_once()
        overlay._window = None
        overlay.destroy()

    def test_idle_and_error_unmap_composited_x11_window(self) -> None:
        """XWayland ignores opacity on override-redirect windows, so unmap them."""
        for state in (RecognitionState.IDLE, RecognitionState.ERROR):
            with self.subTest(state=state):
                overlay, mock_window = self._mock_window_overlay()
                overlay._use_layer_shell = True  # skip positioning
                mock_window.is_composited.return_value = True

                with patch.object(overlay, "_display_is_wayland", return_value=False):
                    overlay.on_recognition_state(RecognitionState.LISTENING)
                    mock_window.get_visible.return_value = True
                    overlay.on_recognition_state(state)

                mock_window.hide.assert_called_once()
                self.assertIsNone(overlay._anim_id)
                overlay._window = None
                overlay.destroy()

    def test_sync_shows_on_listening_hides_on_idle(self):
        overlay = _overlay_without_gtk(enabled=True)
        mock_window = MagicMock()
        mock_window.get_visible.return_value = False
        mock_window.get_display().get_n_monitors.return_value = 1
        mock_window.show_all.side_effect = lambda: setattr(
            mock_window.get_visible, "return_value", True
        )
        overlay._window = mock_window
        overlay._gtk_ready = True
        overlay._use_layer_shell = True  # skip positioning
        overlay._GLib = MagicMock()
        overlay._GLib.timeout_add.return_value = 42
        overlay._drawing_area = MagicMock()
        wayland = patch.object(overlay, "_display_is_wayland", return_value=True)
        wayland.start()
        self.addCleanup(wayland.stop)

        try:
            overlay.on_recognition_state(RecognitionState.LISTENING)
            self.assertTrue(overlay.controller.visible)
            mock_window.show_all.assert_called()
            # Must not call present() — that steals keyboard focus.
            mock_window.present.assert_not_called()
            mock_window.set_opacity.assert_called_with(1.0)

            mock_window.set_opacity.reset_mock()
            overlay.on_recognition_state(RecognitionState.IDLE)
            self.assertFalse(overlay.controller.visible)
            # Idle uses opacity 0 (not hide) so later show cycles do not refocus.
            mock_window.set_opacity.assert_called_with(0.0)
            mock_window.hide.assert_not_called()
        finally:
            overlay._window = None
            overlay._anim_id = None
            overlay.destroy()

    def test_disabled_does_not_show_window(self):
        overlay = _overlay_without_gtk(enabled=False)
        mock_window = MagicMock()
        mock_window.get_visible.return_value = False
        overlay._window = mock_window
        overlay._gtk_ready = True
        overlay._use_layer_shell = True
        overlay._GLib = MagicMock()

        try:
            overlay.on_recognition_state(RecognitionState.LISTENING)
            mock_window.show_all.assert_not_called()
            self.assertFalse(overlay.controller.visible)
        finally:
            overlay._window = None
            overlay.destroy()

    def test_fallback_geometry_change_only_repositions_visible_overlay(self) -> None:
        overlay, win = self._mock_window_overlay()
        self.addCleanup(overlay.destroy)
        with patch.object(overlay, "_layout_bottom_strip") as layout:
            overlay._on_screen_geometry_changed()
            layout.assert_not_called()
            overlay.on_recognition_state(RecognitionState.LISTENING)
            win.show_all.assert_called_once()
            win.get_visible.return_value = True
            layout.reset_mock()
            overlay._on_screen_geometry_changed()
            layout.assert_called_once_with()
            win.show_all.assert_called_once()

    def _mock_layer_overlay(self) -> tuple[DictationOverlay, MagicMock, list]:
        overlay, win = self._mock_window_overlay()
        self.addCleanup(overlay.destroy)
        overlay._use_layer_shell = True
        pending = []
        overlay._GLib.idle_add.side_effect = pending.append
        win.get_display().get_n_monitors.return_value = 1
        win.show_all.side_effect = lambda: setattr(win.get_visible, "return_value", True)
        win.hide.side_effect = lambda: setattr(win.get_visible, "return_value", False)
        return overlay, win, pending

    def test_layer_shell_checks_monitors_at_map_time(self) -> None:
        overlay, win, pending = self._mock_layer_overlay()
        display = win.get_display()
        display.get_n_monitors.return_value = 0
        overlay.on_recognition_state(RecognitionState.LISTENING)
        win.show_all.assert_not_called()
        self.assertIsNone(overlay._anim_id)

        display.get_n_monitors.return_value = 1
        overlay.on_recognition_state(RecognitionState.LISTENING)
        win.show_all.assert_called_once()
        overlay._on_delete_event(win, MagicMock())
        self.assertEqual(len(pending), 1)
        display.get_n_monitors.return_value = 0
        self.assertFalse(pending.pop()())
        win.show_all.assert_called_once()
        self.assertIsNone(overlay._anim_id)
        self.assertFalse(overlay._layer_recovery_attempted)

        display.get_n_monitors.return_value = 1
        overlay._on_screen_geometry_changed()
        self.assertEqual(len(pending), 1)
        self.assertFalse(pending.pop()())
        self.assertEqual(win.show_all.call_count, 2)
        self.assertIsNotNone(overlay._anim_id)
        overlay._on_screen_geometry_changed()
        self.assertFalse(pending)

    def test_layer_shell_rejected_during_show_stays_hidden(self) -> None:
        overlay, win, pending = self._mock_layer_overlay()
        overlay.on_recognition_state(RecognitionState.LISTENING)
        overlay._on_delete_event(win, MagicMock())
        win.reset_mock()

        def reject_surface() -> None:
            win.get_visible.return_value = True
            overlay._on_delete_event(win, MagicMock())

        win.show_all.side_effect = reject_surface
        self.assertFalse(pending.pop()())
        self.assertFalse(pending)
        win.set_opacity.assert_not_called()
        self.assertIsNone(overlay._anim_id)

    def test_layer_shell_rejected_after_recovery_blocks_tray_refresh(self) -> None:
        overlay, win, pending = self._mock_layer_overlay()
        overlay.on_recognition_state(RecognitionState.LISTENING)
        overlay._on_delete_event(win, MagicMock())
        self.assertFalse(pending.pop()())
        overlay._on_delete_event(win, MagicMock())
        self.assertFalse(pending)
        win.reset_mock()

        # TrayIndicator._update_overlay reads the setting before forwarding IDLE.
        overlay.set_enabled(True)
        overlay.on_recognition_state(RecognitionState.IDLE)
        win.show_all.assert_not_called()
        self.assertIsNone(overlay._anim_id)

    def test_processing_mode_shows_and_animates(self):
        overlay = _overlay_without_gtk(enabled=True)
        mock_window = MagicMock()
        mock_window.get_visible.return_value = False
        mock_window.get_display().get_n_monitors.return_value = 1
        mock_window.show_all.side_effect = lambda: setattr(
            mock_window.get_visible, "return_value", True
        )
        overlay._window = mock_window
        overlay._gtk_ready = True
        overlay._use_layer_shell = True
        overlay._GLib = MagicMock()
        overlay._GLib.timeout_add.return_value = 7
        overlay._drawing_area = MagicMock()

        try:
            overlay.on_recognition_state(RecognitionState.PROCESSING)
            self.assertEqual(overlay.controller.mode, MODE_PROCESSING)
            mock_window.show_all.assert_called()
            overlay._GLib.timeout_add.assert_called()
            self.assertEqual(overlay._anim_id, 7)
        finally:
            overlay._window = None
            overlay._anim_id = None
            overlay.destroy()

    def test_start_animation_is_idempotent(self):
        overlay = _overlay_without_gtk(enabled=True)
        overlay._gtk_ready = True
        overlay._window = MagicMock()
        overlay._window.get_visible.return_value = True
        overlay._use_layer_shell = True
        overlay._GLib = MagicMock()
        overlay._GLib.timeout_add.return_value = 99
        overlay._drawing_area = MagicMock()
        overlay._anim_id = 99  # already running

        overlay.controller.set_state(RecognitionState.LISTENING)
        overlay._sync_window()
        overlay._GLib.timeout_add.assert_not_called()

    def test_stop_animation_swallows_source_remove_errors(self):
        overlay = _overlay_without_gtk(enabled=True)
        overlay._GLib = MagicMock()
        overlay._GLib.source_remove.side_effect = RuntimeError("bad id")
        overlay._anim_id = 5
        overlay._stop_animation()
        self.assertIsNone(overlay._anim_id)

    def test_destroy_swallows_window_destroy_errors(self):
        overlay = _overlay_without_gtk(enabled=True)
        mock_window = MagicMock()
        mock_window.destroy.side_effect = RuntimeError("gone")
        overlay._window = mock_window
        overlay._GLib = MagicMock()
        overlay.destroy()
        self.assertIsNone(overlay._window)

    def test_layout_bottom_strip_full_width(self):
        from vocalinux.ui.dictation_overlay import _BOTTOM_MARGIN, _STRIP_HEIGHT

        overlay = _overlay_without_gtk(enabled=True)
        mock_window = MagicMock()
        overlay._window = mock_window
        overlay._drawing_area = MagicMock()
        geom = MagicMock(x=100, y=50, width=1920, height=1080)
        monitor = MagicMock()
        monitor.get_geometry.return_value = geom
        display = MagicMock()
        display.__gtype__ = SimpleNamespace(name="GdkX11Display")
        display.get_primary_monitor.return_value = monitor
        overlay._Gdk = MagicMock()
        overlay._Gdk.Display.get_default.return_value = display

        overlay._layout_bottom_strip()
        # Full-width strip along the bottom of the monitor.
        mock_window.resize.assert_called_once_with(1920, _STRIP_HEIGHT)
        mock_window.move.assert_called_once_with(100, 50 + 1080 - _STRIP_HEIGHT - _BOTTOM_MARGIN)

    def _layout_on_wayland(self, desktop: str) -> DictationOverlay:
        """Lay out the no-layer-shell fallback on a 2560x1600 Wayland monitor.

        GTK3's Gdk typelib has no ``WaylandDisplay`` class, so the display
        must be recognized by its GType name, as ``_display_is_wayland`` does.
        """
        overlay = _overlay_without_gtk(enabled=True)
        overlay._window = MagicMock()
        overlay._drawing_area = MagicMock()
        geom = MagicMock(x=0, y=0, width=2560, height=1600)
        monitor = MagicMock()
        monitor.get_geometry.return_value = geom
        display = MagicMock()
        display.__gtype__ = SimpleNamespace(name="GdkWaylandDisplay")
        display.get_primary_monitor.return_value = monitor
        # Mirror the real GTK3 typelib: Gdk has Display but no WaylandDisplay.
        overlay._Gdk = SimpleNamespace(Display=MagicMock())
        overlay._Gdk.Display.get_default.return_value = display
        overlay._Gtk = MagicMock()
        env = {"XDG_CURRENT_DESKTOP": desktop, "DESKTOP_SESSION": "", "GDMSESSION": ""}
        with patch.dict(os.environ, env):
            os.environ.pop("KDE_FULL_SESSION", None)
            overlay._layout_bottom_strip()
        return overlay

    def test_layout_wayland_fallback_on_kde_is_compact_and_centered(self):
        """KWin lists the full-width strip in the taskbar; KDE gets a compact window (#1030)."""
        from vocalinux.ui.dictation_overlay import _ORB_SIZE, _STRIP_HEIGHT

        overlay = self._layout_on_wayland("KDE")

        overlay._window.resize.assert_called_once_with(_ORB_SIZE, _STRIP_HEIGHT)
        overlay._window.set_position.assert_called_once_with(
            overlay._Gtk.WindowPosition.CENTER_ALWAYS
        )
        overlay._window.move.assert_not_called()

    def test_layout_wayland_fallback_on_gnome_keeps_full_width_strip(self):
        """Mutter ignores CENTER_ALWAYS, so a compact window would sit top-left.

        GNOME keeps the full-width strip, which leaves the orb horizontally centered.
        """
        from vocalinux.ui.dictation_overlay import _STRIP_HEIGHT

        overlay = self._layout_on_wayland("ubuntu:GNOME")

        overlay._window.resize.assert_called_once_with(2560, _STRIP_HEIGHT)
        overlay._window.set_position.assert_not_called()

    def test_layout_falls_back_to_first_monitor(self):
        overlay = _overlay_without_gtk(enabled=True)
        mock_window = MagicMock()
        overlay._window = mock_window
        geom = MagicMock(x=0, y=0, width=800, height=600)
        monitor = MagicMock()
        monitor.get_geometry.return_value = geom
        display = MagicMock()
        display.get_primary_monitor.return_value = None
        display.get_n_monitors.return_value = 1
        display.get_monitor.return_value = monitor
        overlay._Gdk = MagicMock()
        overlay._Gdk.Display.get_default.return_value = display

        overlay._layout_bottom_strip()
        mock_window.move.assert_called_once()
        mock_window.resize.assert_called_once()

    def test_layout_noop_without_display(self):
        overlay = _overlay_without_gtk(enabled=True)
        overlay._window = MagicMock()
        overlay._Gdk = MagicMock()
        overlay._Gdk.Display.get_default.return_value = None
        overlay._layout_bottom_strip()
        overlay._window.move.assert_not_called()

    def test_layout_swallows_errors(self):
        overlay = _overlay_without_gtk(enabled=True)
        overlay._window = MagicMock()
        overlay._Gdk = MagicMock()
        overlay._Gdk.Display.get_default.side_effect = RuntimeError("no gdk")
        overlay._layout_bottom_strip()  # must not raise

    def test_layout_skipped_when_no_window(self):
        overlay = _overlay_without_gtk(enabled=True)
        overlay._window = None
        overlay._layout_bottom_strip()  # must not raise

    def test_sync_layouts_when_layer_shell_unused(self):
        overlay = _overlay_without_gtk(enabled=True)
        overlay._window = MagicMock()
        overlay._window.get_visible.return_value = True
        overlay._gtk_ready = True
        overlay._use_layer_shell = False
        overlay._GLib = MagicMock()
        overlay._GLib.timeout_add.return_value = 1
        overlay._drawing_area = MagicMock()
        with patch.object(overlay, "_layout_bottom_strip") as mock_layout:
            overlay.on_recognition_state(RecognitionState.LISTENING)
            mock_layout.assert_called()

    def test_on_anim_tick_updates_phase_and_returns_visibility(self):
        overlay = _overlay_without_gtk(enabled=True)
        overlay._drawing_area = MagicMock()
        overlay._phase = 0.0
        overlay.controller.set_state(RecognitionState.LISTENING)
        result = overlay._on_anim_tick()
        self.assertTrue(result)
        self.assertGreater(overlay._phase, 0.0)
        overlay._drawing_area.queue_draw.assert_called()

        overlay.controller.set_state(RecognitionState.IDLE)
        self.assertFalse(overlay._on_anim_tick())

    def test_on_realize_sets_click_through_region(self):
        overlay = _overlay_without_gtk(enabled=True)
        mock_gdk_win = MagicMock()
        widget = MagicMock()
        widget.get_window.return_value = mock_gdk_win
        mock_region = MagicMock()
        with patch.dict(
            "sys.modules", {"cairo": MagicMock(Region=MagicMock(return_value=mock_region))}
        ):
            # Force a fresh cairo import inside the method
            import sys

            sys.modules["cairo"].Region.return_value = mock_region
            overlay._on_realize(widget)
        mock_gdk_win.input_shape_combine_region.assert_called_once_with(mock_region, 0, 0)

    def test_on_realize_noop_without_gdk_window(self):
        overlay = _overlay_without_gtk(enabled=True)
        widget = MagicMock()
        widget.get_window.return_value = None
        with patch.dict("sys.modules", {"cairo": MagicMock()}):
            overlay._on_realize(widget)  # must not raise

    def test_on_realize_swallows_errors(self):
        overlay = _overlay_without_gtk(enabled=True)
        widget = MagicMock()
        widget.get_window.side_effect = RuntimeError("no surface")
        overlay._on_realize(widget)

    def test_on_size_allocate_reapplies_shape_when_realized(self):
        overlay = _overlay_without_gtk(enabled=True)
        widget = MagicMock()
        widget.get_realized.return_value = True
        with patch.object(overlay, "_on_realize") as mock_realize:
            overlay._on_size_allocate(widget, MagicMock())
            mock_realize.assert_called_once_with(widget)

    def test_on_size_allocate_skips_when_not_realized(self):
        overlay = _overlay_without_gtk(enabled=True)
        widget = MagicMock()
        widget.get_realized.return_value = False
        with patch.object(overlay, "_on_realize") as mock_realize:
            overlay._on_size_allocate(widget, MagicMock())
            mock_realize.assert_not_called()

    def test_on_draw_hidden_mode_returns_false(self):
        overlay = _overlay_without_gtk(enabled=True)
        widget = MagicMock()
        cr = MagicMock()
        self.assertFalse(overlay._on_draw(widget, cr))
        # The previous frame is erased, and nothing new is drawn over it.
        cr.set_source_rgba.assert_called_once_with(0, 0, 0, 0)
        cr.paint.assert_called_once()
        cr.arc.assert_not_called()

    def test_on_draw_listening_paints_rings_and_ripple(self):
        overlay = _overlay_without_gtk(enabled=True)
        overlay.controller.set_state(RecognitionState.LISTENING)
        overlay._phase = 0.25
        widget = MagicMock()
        widget.get_allocated_width.return_value = 96
        widget.get_allocated_height.return_value = 96
        cr = MagicMock()
        self.assertFalse(overlay._on_draw(widget, cr))
        self.assertTrue(cr.arc.called)
        self.assertTrue(cr.fill.called)
        self.assertEqual(cr.stroke.call_count, 1)  # loudness ring only, no ripple yet

    def test_ripple_follows_audio_peaks_and_expires(self) -> None:
        """set_audio_level over the spike threshold draws a ripple that ends."""
        overlay = _overlay_without_gtk(enabled=True)
        overlay.controller.set_state(RecognitionState.LISTENING)
        overlay._phase = 0.25
        widget = MagicMock()
        widget.get_allocated_width.return_value = 96
        widget.get_allocated_height.return_value = 96

        # Quiet and slowly rising levels never start a ripple.
        overlay.set_audio_level(1.0)
        overlay.set_audio_level(2.4)
        self.assertEqual(overlay._ripple_phase, 1.0)

        # A real peak starts one; a step inside the spike ratio does not retrigger.
        overlay.set_audio_level(50.0)
        self.assertEqual(overlay._ripple_phase, 0.0)
        overlay._ripple_phase = 0.5
        overlay.set_audio_level(60.0)
        self.assertEqual(overlay._ripple_phase, 0.5)

        cr = MagicMock()
        self.assertFalse(overlay._on_draw(widget, cr))
        self.assertEqual(cr.stroke.call_count, 2)  # loudness ring + ripple

        # The ripple expands over its ~650ms of ticks and then stops drawing.
        while overlay._ripple_phase < 1.0:
            overlay._on_anim_tick()
        cr_done = MagicMock()
        self.assertFalse(overlay._on_draw(widget, cr_done))
        self.assertEqual(cr_done.stroke.call_count, 1)

    def test_ripple_radius_stays_inside_window(self) -> None:
        """The ripple circle plus its stroke never exceeds the window."""
        from vocalinux.ui.dictation_overlay import _RIPPLE_STROKE_WIDTH

        overlay = _overlay_without_gtk(enabled=True)
        overlay.controller.set_state(RecognitionState.LISTENING)
        overlay.set_audio_level(80.0)
        overlay._ripple_phase = 0.0
        widget = MagicMock()
        widget.get_allocated_width.return_value = 96
        widget.get_allocated_height.return_value = 96

        max_r = 0.0
        for _ in range(60):  # span the whole ripple expansion
            cr = MagicMock()
            self.assertFalse(overlay._on_draw(widget, cr))
            for arc_call in cr.arc.call_args_list:
                max_r = max(max_r, arc_call.args[2])
            overlay._on_anim_tick()

        limit = 96 / 2 - _RIPPLE_STROKE_WIDTH / 2
        self.assertLessEqual(max_r, limit)

    def test_on_draw_processing_uses_muted_pulse(self):
        overlay = _overlay_without_gtk(enabled=True)
        overlay.controller.set_state(RecognitionState.PROCESSING)
        overlay._phase = 0.5
        widget = MagicMock()
        widget.get_allocated_width.return_value = 96
        widget.get_allocated_height.return_value = 96
        cr = MagicMock()
        self.assertFalse(overlay._on_draw(widget, cr))
        self.assertTrue(cr.fill.called)

    def test_on_draw_works_when_cairo_import_fails(self):
        """Drawing still works if the cairo module is unavailable."""
        overlay = _overlay_without_gtk(enabled=True)
        overlay.controller.set_state(RecognitionState.LISTENING)
        overlay._phase = 0.1
        widget = MagicMock()
        widget.get_allocated_width.return_value = 96
        widget.get_allocated_height.return_value = 96
        cr = MagicMock()

        import builtins

        real_import = builtins.__import__

        def blocked_import(name, *args, **kwargs):
            if name == "cairo" or name.startswith("cairo."):
                raise ImportError("no cairo")
            return real_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=blocked_import):
            self.assertFalse(overlay._on_draw(widget, cr))
        self.assertTrue(cr.paint.called)
        self.assertTrue(cr.fill.called)

    def test_sync_without_drawing_area_still_starts_animation(self):
        overlay = _overlay_without_gtk(enabled=True)
        overlay._window = MagicMock()
        overlay._window.get_visible.return_value = True
        overlay._gtk_ready = True
        overlay._use_layer_shell = True
        overlay._GLib = MagicMock()
        overlay._GLib.timeout_add.return_value = 3
        overlay._drawing_area = None
        overlay.on_recognition_state(RecognitionState.LISTENING)
        overlay._GLib.timeout_add.assert_called()

    def test_anim_tick_without_drawing_area(self):
        overlay = _overlay_without_gtk(enabled=True)
        overlay._drawing_area = None
        overlay.controller.set_state(RecognitionState.LISTENING)
        self.assertTrue(overlay._on_anim_tick())

    def test_layout_when_no_monitors(self):
        overlay = _overlay_without_gtk(enabled=True)
        overlay._window = MagicMock()
        display = MagicMock()
        display.get_primary_monitor.return_value = None
        display.get_n_monitors.return_value = 0
        overlay._Gdk = MagicMock()
        overlay._Gdk.Display.get_default.return_value = display
        overlay._layout_bottom_strip()
        overlay._window.move.assert_not_called()

    def test_controller_enabled_property(self):
        ctrl = DictationOverlayController(enabled=True)
        self.assertTrue(ctrl.enabled)
        ctrl.set_enabled(False)
        self.assertFalse(ctrl.enabled)


class _FakeLayerShell:
    """Minimal layer-shell stand-in so hasattr() works like real GI."""

    class Layer:
        OVERLAY = "OVERLAY"

    class Edge:
        BOTTOM = "BOTTOM"
        LEFT = "LEFT"
        RIGHT = "RIGHT"

    class KeyboardMode:
        NONE = "NONE"

    def __init__(self, *, supported=True, fail_init=False, keyboard_mode=True):
        self._supported = supported
        self._fail_init = fail_init
        self._keyboard_mode = keyboard_mode
        self.init_for_window = MagicMock(side_effect=RuntimeError("nope") if fail_init else None)
        self.set_layer = MagicMock()
        self.set_anchor = MagicMock()
        self.set_margin = MagicMock()
        self.set_exclusive_zone = MagicMock()
        if keyboard_mode:
            self.set_keyboard_mode = MagicMock()
        else:
            self.set_keyboard_interactivity = MagicMock()

    def is_supported(self):
        return self._supported


class TestTryImportLayerShell(unittest.TestCase):
    """Cover soft GtkLayerShell import without requiring the package."""

    def test_returns_none_when_require_version_fails(self):
        from vocalinux.ui.dictation_overlay import _try_import_layer_shell

        mock_gi = MagicMock()
        mock_gi.require_version.side_effect = ValueError("no namespace")
        with patch.dict("sys.modules", {"gi": mock_gi, "gi.repository": MagicMock()}):
            self.assertIsNone(_try_import_layer_shell())

    def test_returns_module_when_available(self):
        from vocalinux.ui.dictation_overlay import _try_import_layer_shell

        fake_shell = object()
        mock_gi = MagicMock()
        mock_repo = MagicMock()
        mock_repo.GtkLayerShell = fake_shell
        with patch.dict("sys.modules", {"gi": mock_gi, "gi.repository": mock_repo}):
            result = _try_import_layer_shell()
        self.assertIs(result, fake_shell)


class TestInitGtkWindowWithMocks(unittest.TestCase):
    """
    Drive the real _init_gtk_window path with fully mocked GI modules.
    Restores sys.modules afterwards so other tests stay isolated.
    """

    def setUp(self):
        import sys

        self._sys = sys
        self._saved = {k: sys.modules.get(k) for k in ("gi", "gi.repository", "cairo")}

    def tearDown(self):
        import sys

        for key, val in self._saved.items():
            if val is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = val

    def _install_gi_mocks(self):
        import sys

        mock_gi = MagicMock()
        mock_gtk = MagicMock()
        mock_gdk = MagicMock()
        mock_glib = MagicMock()
        mock_window = MagicMock()
        mock_drawing = MagicMock()
        mock_screen = MagicMock()
        mock_visual = MagicMock()

        mock_gtk.Window.return_value = mock_window
        mock_gtk.DrawingArea.return_value = mock_drawing
        mock_gtk.WindowType.TOPLEVEL = "TOPLEVEL"
        mock_gdk.WindowTypeHint.NOTIFICATION = "NOTIFICATION"
        mock_window.get_screen.return_value = mock_screen
        mock_screen.get_rgba_visual.return_value = mock_visual

        mock_repo = MagicMock()
        mock_repo.Gtk = mock_gtk
        mock_repo.Gdk = mock_gdk
        mock_repo.GLib = mock_glib

        sys.modules["gi"] = mock_gi
        sys.modules["gi.repository"] = mock_repo

        return {
            "gi": mock_gi,
            "gtk": mock_gtk,
            "gdk": mock_gdk,
            "glib": mock_glib,
            "window": mock_window,
            "drawing": mock_drawing,
            "screen": mock_screen,
            "visual": mock_visual,
            "repo": mock_repo,
        }

    def test_init_sets_passive_window_flags(self):
        mocks = self._install_gi_mocks()
        with patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=None):
            overlay = DictationOverlay(enabled=True)

        self.assertTrue(overlay._gtk_ready)
        win = mocks["window"]
        win.set_decorated.assert_called_with(False)
        win.set_keep_above.assert_called_with(True)
        win.set_accept_focus.assert_called_with(False)
        win.set_can_focus.assert_called_with(False)
        win.set_focus_on_map.assert_called_with(False)
        win.set_skip_taskbar_hint.assert_called_with(True)
        win.set_skip_pager_hint.assert_called_with(True)
        win.set_app_paintable.assert_called_with(True)
        win.set_visual.assert_called_with(mocks["visual"])
        win.add.assert_called_with(mocks["drawing"])
        mocks["drawing"].connect.assert_any_call("draw", overlay._on_draw)
        win.connect.assert_any_call("realize", overlay._on_realize)
        win.connect.assert_any_call("delete-event", overlay._on_delete_event)
        self.assertFalse(overlay._use_layer_shell)
        overlay.destroy()

    def test_init_schedules_overlay_prewarm(self) -> None:
        mocks = self._install_gi_mocks()
        with patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=None):
            overlay = DictationOverlay(enabled=True)

        mocks["glib"].idle_add.assert_called_once_with(overlay.prewarm)
        overlay.destroy()

    def test_init_with_layer_shell_keyboard_mode(self):
        shell = _FakeLayerShell(keyboard_mode=True)
        self._install_gi_mocks()
        with patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=shell):
            overlay = DictationOverlay(enabled=True)

        self.assertTrue(overlay._use_layer_shell)
        shell.init_for_window.assert_called_once()
        shell.set_layer.assert_called_once()
        # Bottom + left + right anchors → full-width strip, orb drawn at center.
        self.assertGreaterEqual(shell.set_anchor.call_count, 3)
        shell.set_keyboard_mode.assert_called_once()
        overlay.destroy()

    def test_init_with_layer_shell_keyboard_interactivity_fallback(self):
        shell = _FakeLayerShell(keyboard_mode=False)
        self._install_gi_mocks()
        with patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=shell):
            overlay = DictationOverlay(enabled=True)

        self.assertTrue(overlay._use_layer_shell)
        shell.set_keyboard_interactivity.assert_called_once_with(overlay._window, False)
        overlay.destroy()

    def test_init_layer_shell_setup_failure_falls_back(self):
        shell = _FakeLayerShell(fail_init=True)
        self._install_gi_mocks()
        with patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=shell):
            overlay = DictationOverlay(enabled=True)

        self.assertTrue(overlay._gtk_ready)
        self.assertFalse(overlay._use_layer_shell)
        overlay.destroy()

    def test_init_without_rgba_visual(self):
        mocks = self._install_gi_mocks()
        mocks["screen"].get_rgba_visual.return_value = None
        with patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=None):
            overlay = DictationOverlay(enabled=True)

        mocks["window"].set_visual.assert_not_called()
        self.assertTrue(overlay._gtk_ready)
        overlay.destroy()

    def test_layer_shell_not_supported(self):
        shell = _FakeLayerShell(supported=False)
        self._install_gi_mocks()
        with patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=shell):
            overlay = DictationOverlay(enabled=True)
        self.assertFalse(overlay._use_layer_shell)
        shell.init_for_window.assert_not_called()
        overlay.destroy()

    def _set_display_gtype(self, mocks: dict[str, MagicMock], gtype_name: str) -> None:
        """Configure the mocked Gdk display's GType name (Wayland vs X11)."""
        display = SimpleNamespace(__gtype__=SimpleNamespace(name=gtype_name))
        mocks["gdk"].Display.get_default.return_value = display

    def test_kde_wayland_without_layer_shell_skips_window_and_prewarm(self) -> None:
        """KDE Plasma Wayland without GtkLayerShell must not create a fallback window (#1030, #1060)."""
        mocks = self._install_gi_mocks()
        self._set_display_gtype(mocks, "GdkWaylandDisplay")
        env = {"XDG_CURRENT_DESKTOP": "KDE", "DESKTOP_SESSION": "plasma", "GDMSESSION": ""}

        with (
            patch.dict(os.environ, env),
            patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=None),
            self.assertLogs("vocalinux.ui.dictation_overlay", level=logging.INFO) as logs,
        ):
            os.environ.pop("KDE_FULL_SESSION", None)
            overlay = DictationOverlay(enabled=True, on_close_request=MagicMock())

        self.assertFalse(overlay._gtk_ready)
        self.assertFalse(overlay._use_layer_shell)
        self.assertIsNone(overlay._window)
        mocks["gtk"].Window.assert_not_called()
        mocks["glib"].idle_add.assert_not_called()
        self.assertTrue(any("gtk-layer-shell" in msg for msg in logs.output))

        # Recognition state transitions and Settings toggles remain safe no-ops.
        overlay.on_recognition_state(RecognitionState.LISTENING)
        self.assertTrue(overlay.controller.visible)
        overlay.set_enabled(False)
        overlay.set_enabled(True)
        mocks["gtk"].Window.assert_not_called()
        overlay.destroy()

    def test_kde_wayland_with_unsupported_layer_shell_skips_window(self) -> None:
        """KDE Plasma Wayland skips the fallback when GtkLayerShell reports unsupported."""
        mocks = self._install_gi_mocks()
        self._set_display_gtype(mocks, "GdkWaylandDisplay")
        shell = _FakeLayerShell(supported=False)
        env = {"KDE_FULL_SESSION": "true", "XDG_CURRENT_DESKTOP": "", "DESKTOP_SESSION": ""}

        with (
            patch.dict(os.environ, env),
            patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=shell),
        ):
            overlay = DictationOverlay(enabled=True)

        self.assertFalse(overlay._gtk_ready)
        self.assertFalse(overlay._use_layer_shell)
        self.assertIsNone(overlay._window)
        mocks["gtk"].Window.assert_not_called()
        mocks["glib"].idle_add.assert_not_called()
        shell.init_for_window.assert_not_called()
        overlay.destroy()

    def test_kde_wayland_with_layer_shell_support_check_error_skips_window(self) -> None:
        """An error from GtkLayerShell.is_supported() cleanly disables the KDE Wayland fallback."""
        mocks = self._install_gi_mocks()
        self._set_display_gtype(mocks, "GdkWaylandDisplay")
        shell = _FakeLayerShell(supported=True)
        shell.is_supported = MagicMock(side_effect=RuntimeError("probe boom"))  # type: ignore[method-assign]
        env = {"XDG_CURRENT_DESKTOP": "KDE", "DESKTOP_SESSION": "", "GDMSESSION": ""}

        with (
            patch.dict(os.environ, env),
            patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=shell),
        ):
            os.environ.pop("KDE_FULL_SESSION", None)
            overlay = DictationOverlay(enabled=True)

        self.assertFalse(overlay._gtk_ready)
        self.assertFalse(overlay._use_layer_shell)
        self.assertIsNone(overlay._window)
        mocks["gtk"].Window.assert_not_called()
        mocks["glib"].idle_add.assert_not_called()
        overlay.destroy()

    def test_kde_wayland_with_layer_shell_init_failure_destroys_window(self) -> None:
        """If layer-shell init fails on KDE Wayland, tear down the temporary toplevel."""
        mocks = self._install_gi_mocks()
        self._set_display_gtype(mocks, "GdkWaylandDisplay")
        shell = _FakeLayerShell(fail_init=True)
        env = {"XDG_CURRENT_DESKTOP": "KDE", "DESKTOP_SESSION": "", "GDMSESSION": ""}

        with (
            patch.dict(os.environ, env),
            patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=shell),
        ):
            os.environ.pop("KDE_FULL_SESSION", None)
            overlay = DictationOverlay(enabled=True)

        self.assertFalse(overlay._gtk_ready)
        self.assertFalse(overlay._use_layer_shell)
        self.assertIsNone(overlay._window)
        mocks["window"].destroy.assert_called_once()
        mocks["window"].show_all.assert_not_called()
        mocks["glib"].idle_add.assert_not_called()
        overlay.destroy()

    def test_kde_wayland_with_layer_shell_uses_layer_surface_without_startup_map(self) -> None:
        """KDE Plasma Wayland with GtkLayerShell keeps the layer overlay and skips startup map."""
        mocks = self._install_gi_mocks()
        self._set_display_gtype(mocks, "GdkWaylandDisplay")
        mocks["window"].get_visible.return_value = False
        shell = _FakeLayerShell(supported=True, keyboard_mode=True)
        env = {"XDG_CURRENT_DESKTOP": "KDE", "DESKTOP_SESSION": "plasma", "GDMSESSION": ""}

        with (
            patch.dict(os.environ, env),
            patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=shell),
        ):
            os.environ.pop("KDE_FULL_SESSION", None)
            overlay = DictationOverlay(enabled=True)
            self.assertFalse(overlay.prewarm())

        self.assertTrue(overlay._gtk_ready)
        self.assertTrue(overlay._use_layer_shell)
        self.assertIs(overlay._window, mocks["window"])
        shell.init_for_window.assert_called_once_with(mocks["window"])
        shell.set_keyboard_mode.assert_called_once()
        mocks["window"].show_all.assert_not_called()
        overlay.destroy()

    def test_kde_wayland_layer_shell_delete_recovers_active_overlay(self) -> None:
        mocks = self._install_gi_mocks()
        self._set_display_gtype(mocks, "GdkWaylandDisplay")
        win = mocks["window"]
        win.get_visible.return_value = False
        win.get_display().get_n_monitors.return_value = 1
        win.show_all.side_effect = lambda: setattr(win.get_visible, "return_value", True)
        win.hide.side_effect = lambda: setattr(win.get_visible, "return_value", False)
        pending = []
        mocks["glib"].idle_add.side_effect = pending.append
        on_close = MagicMock()
        shell = _FakeLayerShell()
        with (
            patch("vocalinux.ui.dictation_overlay._is_kde_session", return_value=True),
            patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=shell),
        ):
            overlay = DictationOverlay(on_close_request=on_close)
            pending.pop()()  # Startup prewarm.
            overlay.on_recognition_state(RecognitionState.LISTENING)
            win.reset_mock()
            self.assertTrue(overlay._on_delete_event(win, MagicMock()))
            self.assertFalse(win.get_visible())
            self.assertIsNone(overlay._anim_id)
            self.assertFalse(overlay._close_request_pending)
            overlay._on_delete_event(win, MagicMock())
            overlay.set_enabled(True)
            win.show_all.assert_not_called()
            self.assertIsNone(overlay._anim_id)
            self.assertEqual(len(pending), 1)
            self.assertFalse(pending.pop()())
            win.show_all.assert_called_once()
            win.set_opacity.assert_called_once_with(1.0)
            self.assertIsNotNone(overlay._anim_id)

            overlay.on_recognition_state(RecognitionState.IDLE)
            overlay._on_delete_event(win, MagicMock())
            self.assertFalse(win.get_visible())
            self.assertFalse(pending)
            overlay.on_recognition_state(RecognitionState.LISTENING)
            overlay._on_delete_event(win, MagicMock())
            overlay.destroy()
            self.assertFalse(pending.pop()())
            self.assertEqual(win.show_all.call_count, 2)
            win.present.assert_not_called()
            on_close.assert_not_called()

    def test_kde_x11_without_layer_shell_keeps_overlay_window(self) -> None:
        """KDE Plasma on X11 keeps the override-redirect overlay without GtkLayerShell."""
        mocks = self._install_gi_mocks()
        self._set_display_gtype(mocks, "GdkX11Display")
        mocks["window"].get_visible.return_value = False
        env = {"XDG_CURRENT_DESKTOP": "KDE", "DESKTOP_SESSION": "plasma", "GDMSESSION": ""}

        with (
            patch.dict(os.environ, env),
            patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=None),
        ):
            os.environ.pop("KDE_FULL_SESSION", None)
            overlay = DictationOverlay(enabled=True)
            self.assertFalse(overlay.prewarm())

        self.assertTrue(overlay._gtk_ready)
        self.assertFalse(overlay._use_layer_shell)
        self.assertIs(overlay._window, mocks["window"])
        # X11 does not prewarm at startup; it maps on demand when listening.
        mocks["window"].show_all.assert_not_called()
        overlay.destroy()

    def test_gnome_wayland_without_layer_shell_keeps_prewarm_and_dock_quit(self) -> None:
        """GNOME Wayland keeps the prewarmed fallback and dock Quit (#998, #1010, #1028)."""
        mocks = self._install_gi_mocks()
        self._set_display_gtype(mocks, "GdkWaylandDisplay")
        mocks["window"].get_visible.return_value = False
        on_close = MagicMock()
        env = {"XDG_CURRENT_DESKTOP": "ubuntu:GNOME", "DESKTOP_SESSION": "ubuntu", "GDMSESSION": ""}

        with (
            patch.dict(os.environ, env),
            patch("vocalinux.ui.dictation_overlay._try_import_layer_shell", return_value=None),
        ):
            os.environ.pop("KDE_FULL_SESSION", None)
            overlay = DictationOverlay(enabled=True, on_close_request=on_close)
            mocks["glib"].idle_add.assert_called_once_with(overlay.prewarm)

            with patch.object(overlay, "_layout_bottom_strip"):
                self.assertFalse(overlay.prewarm())

            mocks["window"].show_all.assert_called_once()
            mocks["window"].set_opacity.assert_called_with(0.0)

            mocks["glib"].idle_add.reset_mock()
            self.assertTrue(overlay._on_delete_event(mocks["window"], MagicMock()))
            mocks["glib"].idle_add.assert_called_once()
            scheduled = mocks["glib"].idle_add.call_args.args[0]
            self.assertFalse(scheduled())
            on_close.assert_called_once_with()

        overlay.destroy()


def _load_settings_method(method_name: str):
    """
    Load a SettingsDialog method with the module's real globals.

    conftest replaces gi.repository with a MagicMock, so Gtk's widget classes
    are not subclassable and the module cannot be imported as-is. Swapping in
    real (empty) classes for just the bases it subclasses lets the import run
    the same way CI executes the method — with every module-level name in
    scope — then the imported module is dropped again so later tests still see
    only the conftest mocks.
    """
    repository = sys.modules["gi.repository"]
    previous_gtk = repository.Gtk
    gtk_stub = MagicMock()
    gtk_stub.Box = type("Box", (), {})
    gtk_stub.ListBoxRow = type("ListBoxRow", (), {})
    gtk_stub.Dialog = type("Dialog", (), {})
    repository.Gtk = gtk_stub
    try:
        module = importlib.import_module("vocalinux.ui.settings_dialog")
    finally:
        repository.Gtk = previous_gtk
        sys.modules.pop("vocalinux.ui.settings_dialog", None)
    return getattr(module.SettingsDialog, method_name)


# Loaded once at import time so it is not turned into a bound method on the
# test class (which would inject the TestCase as an extra argument).
_SETTINGS_OVERLAY_TOGGLE = _load_settings_method("_on_show_overlay_toggled")


class TestShowOverlaySettingsToggle(unittest.TestCase):
    """Cover SettingsDialog._on_show_overlay_toggled (shipped method body)."""

    def _make_dialog(self, callback=None):
        dialog = MagicMock()
        dialog._initializing = False
        dialog._applying_settings = False
        dialog.config_manager = MagicMock()
        dialog.overlay_enabled_callback = callback
        return dialog

    def test_toggle_saves_config_and_invokes_callback(self):
        callback = MagicMock()
        dialog = self._make_dialog(callback=callback)

        result = _SETTINGS_OVERLAY_TOGGLE(dialog, None, True)

        dialog.config_manager.set_overlay_enabled.assert_called_once_with(True)
        dialog.config_manager.save_settings.assert_called_once()
        callback.assert_called_once_with(True)
        self.assertFalse(result)

    def test_toggle_disable_without_callback(self):
        dialog = self._make_dialog(callback=None)

        result = _SETTINGS_OVERLAY_TOGGLE(dialog, None, False)

        dialog.config_manager.set_overlay_enabled.assert_called_once_with(False)
        dialog.config_manager.save_settings.assert_called_once()
        self.assertFalse(result)

    def test_toggle_ignored_while_initializing(self):
        dialog = self._make_dialog(callback=MagicMock())
        dialog._initializing = True

        result = _SETTINGS_OVERLAY_TOGGLE(dialog, None, True)

        dialog.config_manager.set_overlay_enabled.assert_not_called()
        self.assertFalse(result)

    def test_toggle_ignored_while_applying(self):
        dialog = self._make_dialog(callback=MagicMock())
        dialog._applying_settings = True

        result = _SETTINGS_OVERLAY_TOGGLE(dialog, None, True)

        dialog.config_manager.set_overlay_enabled.assert_not_called()
        self.assertFalse(result)

    def test_toggle_swallows_callback_errors(self):
        callback = MagicMock(side_effect=RuntimeError("overlay boom"))
        dialog = self._make_dialog(callback=callback)

        result = _SETTINGS_OVERLAY_TOGGLE(dialog, None, True)
        self.assertFalse(result)
        callback.assert_called_once_with(True)


class TestOverlayConfigMissingUiSection(unittest.TestCase):
    """Cover set_overlay_enabled when the ui section is absent."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.temp_config_dir = os.path.join(self.temp_dir.name, ".config/vocalinux")
        _ensure_test_config_dir(self.temp_config_dir)
        self.temp_config_file = os.path.join(self.temp_config_dir, "config.json")
        self.config_dir_patcher = patch(
            "vocalinux.ui.config_manager.CONFIG_DIR", self.temp_config_dir
        )
        self.config_file_patcher = patch(
            "vocalinux.ui.config_manager.CONFIG_FILE", self.temp_config_file
        )
        self.makedirs_patcher = patch(
            "vocalinux.ui.config_manager.os.makedirs",
            side_effect=lambda path, exist_ok=True: _ensure_test_config_dir(path),
        )
        self.config_dir_patcher.start()
        self.config_file_patcher.start()
        self.makedirs_patcher.start()

    def tearDown(self):
        self.config_dir_patcher.stop()
        self.config_file_patcher.stop()
        self.makedirs_patcher.stop()
        self.temp_dir.cleanup()

    def test_set_overlay_creates_ui_section(self):
        cm = ConfigManager()
        del cm.config["ui"]
        cm.set_overlay_enabled(False)
        self.assertIn("ui", cm.config)
        self.assertFalse(cm.is_overlay_enabled())

    def test_is_overlay_enabled_defaults_true_without_key(self):
        cm = ConfigManager()
        cm.config["ui"] = {}
        self.assertTrue(cm.is_overlay_enabled())


if __name__ == "__main__":
    unittest.main()
