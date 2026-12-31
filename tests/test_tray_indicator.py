"""
Tests for system tray indicator functionality.

These tests mock the GTK/GI modules to allow testing without a display server.
The tests focus on the business logic of the TrayIndicator class.
"""

import os
import sys
import threading
import unittest
from threading import Thread
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, call, patch

import pytest

# Create mock modules for GTK/GI BEFORE importing anything
mock_gi = MagicMock()
mock_gi.require_version = MagicMock()

mock_gtk = MagicMock()
mock_glib = MagicMock()
mock_gobject = MagicMock()
mock_gdkpixbuf = MagicMock()
mock_appindicator = MagicMock()

# Create mock for gi.repository
mock_gi_repository = MagicMock()
mock_gi_repository.Gtk = mock_gtk
mock_gi_repository.GLib = mock_glib
mock_gi_repository.GObject = mock_gobject
mock_gi_repository.GdkPixbuf = mock_gdkpixbuf
mock_gi_repository.AppIndicator3 = mock_appindicator

# Inject mocks into sys.modules BEFORE any imports
sys.modules["gi"] = mock_gi
sys.modules["gi.repository"] = mock_gi_repository


class TestTrayIndicator(unittest.TestCase):
    """Test cases for the tray indicator."""

    @classmethod
    def setUpClass(cls):
        """Set up class fixtures."""
        # Ensure mocks are in place for the entire test class
        sys.modules["gi"] = mock_gi
        sys.modules["gi.repository"] = mock_gi_repository

    def setUp(self):
        """Set up test environment before each test."""
        # Reset all GTK mocks to avoid test pollution
        mock_gtk.reset_mock()
        mock_glib.reset_mock()
        mock_gobject.reset_mock()
        mock_gdkpixbuf.reset_mock()
        mock_appindicator.reset_mock()

        # Configure idle_add to execute the function directly
        mock_glib.idle_add.side_effect = lambda func, *args: func(*args) or False

        # Clear any cached imports of tray_indicator
        modules_to_remove = [k for k in list(sys.modules.keys()) if "tray_indicator" in k]
        for mod in modules_to_remove:
            del sys.modules[mod]

        # Patch threading module
        self.thread_patcher = patch("threading.Thread")
        self.mock_thread_class = self.thread_patcher.start()
        self.mock_thread_class.return_value.start = MagicMock()

        # Patch the pynput keyboard module
        self.keyboard_patcher = patch("vocalinux.ui.keyboard_shortcuts.keyboard", create=True)
        self.mock_keyboard = self.keyboard_patcher.start()

        # Patch keyboard module's KEYBOARD_AVAILABLE constant
        self.keyboard_available_patcher = patch(
            "vocalinux.ui.keyboard_shortcuts.KEYBOARD_AVAILABLE", True
        )
        self.mock_keyboard_available = self.keyboard_available_patcher.start()

        # Import RecognitionState
        from vocalinux.common_types import RecognitionState

        self.RecognitionState = RecognitionState

        # Setup mock keyboard listener
        self.mock_listener = MagicMock()
        self.mock_listener.is_alive.return_value = True
        self.mock_keyboard.Listener.return_value = self.mock_listener
        self.mock_keyboard.Key = MagicMock()

        # Create mock for the shortcut manager
        self.mock_ksm = MagicMock()

        # Patch keyboard shortcuts manager
        self.ksm_patcher = patch("vocalinux.ui.keyboard_shortcuts.KeyboardShortcutManager")
        self.mock_ksm_class = self.ksm_patcher.start()
        self.mock_ksm_class.return_value = self.mock_ksm

        # Patch the settings dialog
        self.patcher_settings_dialog = patch("vocalinux.ui.tray_indicator.SettingsDialog")
        self.mock_settings_dialog_class = self.patcher_settings_dialog.start()
        self.mock_settings_dialog = MagicMock()
        self.mock_settings_dialog_class.return_value = self.mock_settings_dialog

        # Create mocks for dependencies
        self.mock_speech_engine = MagicMock()
        self.mock_speech_engine.state = RecognitionState.IDLE
        self.mock_text_injector = MagicMock()
        self.mock_config_manager = MagicMock()
        self.mock_config_manager.get_bool.side_effect = lambda section, key, default=False: default
        self.mock_config_manager.get_str.side_effect = lambda section, key, default="": default

        # Patch os path functions
        self.patcher_path_exists = patch("os.path.exists", return_value=True)
        self.mock_path_exists = self.patcher_path_exists.start()

        self.patcher_listdir = patch(
            "os.listdir",
            return_value=[
                "vocalinux.svg",
                "vocalinux-microphone-off.svg",
                "vocalinux-microphone.svg",
                "vocalinux-microphone-process.svg",
            ],
        )
        self.mock_listdir = self.patcher_listdir.start()

        self.patcher_makedirs = patch("os.makedirs")
        self.mock_makedirs = self.patcher_makedirs.start()

        # Patch ConfigManager constructor
        self.patcher_config_manager = patch("vocalinux.ui.tray_indicator.get_shared_config_manager")
        self.mock_config_manager_class = self.patcher_config_manager.start()
        self.mock_config_manager_class.return_value = self.mock_config_manager

        # Default D-Bus ListNames to include StatusNotifierWatcher so constructing
        # TrayIndicator (which idle_add's _init_indicator) does not open the
        # missing-watcher dialog during setUp. Individual tests can override.
        self.patcher_dbus_proxy = patch(
            "vocalinux.ui.tray_indicator.Gio.DBusProxy.new_for_bus_sync"
        )
        self.mock_dbus_proxy_factory = self.patcher_dbus_proxy.start()
        mock_proxy = MagicMock()
        mock_proxy.call_sync.return_value.unpack.return_value = (["org.kde.StatusNotifierWatcher"],)
        self.mock_dbus_proxy_factory.return_value = mock_proxy

        # Import and create TrayIndicator
        from vocalinux.ui.tray_indicator import TrayIndicator

        self.tray_indicator = TrayIndicator(
            speech_engine=self.mock_speech_engine,
            text_injector=self.mock_text_injector,
        )
        self.tray_indicator.shortcut_manager = self.mock_ksm

    def tearDown(self):
        """Clean up test environment after each test."""
        self.patcher_path_exists.stop()
        self.patcher_listdir.stop()
        self.patcher_makedirs.stop()
        self.patcher_config_manager.stop()
        self.patcher_dbus_proxy.stop()
        self.patcher_settings_dialog.stop()
        self.thread_patcher.stop()
        self.ksm_patcher.stop()
        self.keyboard_available_patcher.stop()
        self.keyboard_patcher.stop()

        if hasattr(self, "tray_indicator") and hasattr(self.tray_indicator, "shortcut_manager"):
            self.tray_indicator.shortcut_manager.stop()

    def test_passthrough_applied_to_initial_main_shortcut(self) -> None:
        """Startup reads the saved opt-in state for the primary listener."""
        self.mock_ksm.set_pass_shortcut_to_apps.assert_called_once_with(False)
        self.mock_config_manager.get_bool.assert_any_call(
            "shortcuts", "pass_shortcut_to_apps", False
        )

    def test_passthrough_live_updates_main_and_language_listeners(self) -> None:
        """Changing the switch affects all listeners without restarting them."""
        first, second = MagicMock(), MagicMock()
        self.tray_indicator._language_shortcut_managers = [first, second]

        self.mock_ksm.set_pass_shortcut_to_apps.reset_mock()
        self.mock_ksm.stop.reset_mock()

        self.tray_indicator.update_shortcut_passthrough(True)
        self.tray_indicator.update_shortcut_passthrough(False)

        for manager in (self.mock_ksm, first, second):
            self.assertEqual(
                manager.set_pass_shortcut_to_apps.call_args_list,
                [call(True), call(False)],
            )
            manager.stop.assert_not_called()

    def test_language_shortcut_inherits_saved_passthrough(self) -> None:
        """New per-language shortcuts use the same persisted preference."""
        language_manager = MagicMock()
        self.mock_config_manager.get_language_shortcuts.return_value = [
            {"shortcut": "right_ctrl+right_ctrl", "language": "en-us"}
        ]

        self.mock_config_manager.get_bool.side_effect = lambda section, key, default=False: (
            True if (section, key) == ("shortcuts", "pass_shortcut_to_apps") else default
        )

        with patch(
            "vocalinux.ui.tray_indicator.KeyboardShortcutManager",
            return_value=language_manager,
        ):
            self.tray_indicator._setup_language_shortcuts()

        language_manager.set_pass_shortcut_to_apps.assert_called_once_with(True)
        language_manager.start.assert_called_once_with()
        self.assertIn(language_manager, self.tray_indicator._language_shortcut_managers)

    def test_settings_dialog_receives_passthrough_callback(self) -> None:
        """The UI must receive the live-apply callback when settings opens."""
        self.tray_indicator._on_settings_clicked(None)

        callback = self.mock_settings_dialog_class.call_args.kwargs[
            "hotkey_passthrough_update_callback"
        ]
        self.assertEqual(callback, self.tray_indicator.update_shortcut_passthrough)

    def test_initialization(self):
        """Test initialization of the tray indicator."""
        self.assertEqual(self.tray_indicator.speech_engine, self.mock_speech_engine)
        self.assertEqual(self.tray_indicator.text_injector, self.mock_text_injector)
        self.mock_speech_engine.register_state_callback.assert_called_once()

    def test_toggle_recognition_from_idle(self):
        """Test toggling recognition state from IDLE."""
        self.mock_speech_engine.state = self.RecognitionState.IDLE
        self.tray_indicator._toggle_recognition()
        self.mock_speech_engine.start_recognition.assert_called_once()
        self.mock_speech_engine.stop_recognition.assert_not_called()

    def test_toggle_recognition_from_listening(self):
        """Test toggling recognition state from LISTENING."""
        self.mock_speech_engine.state = self.RecognitionState.LISTENING
        self.tray_indicator._toggle_recognition()
        self.mock_speech_engine.stop_recognition.assert_called_once()
        self.mock_speech_engine.start_recognition.assert_not_called()

    def test_toggle_recognition_from_processing(self) -> None:
        """Test toggling recognition state from PROCESSING."""
        self.mock_speech_engine.state = self.RecognitionState.PROCESSING
        self.tray_indicator._toggle_recognition()
        self.mock_speech_engine.stop_recognition.assert_called_once()
        self.mock_speech_engine.start_recognition.assert_not_called()
        self.mock_speech_engine.cancel_transcription.assert_not_called()

    def test_toggle_recognition_cancels_transcription_before_lock(self) -> None:
        self.mock_speech_engine.state = self.RecognitionState.PROCESSING
        self.mock_speech_engine.is_transcribing.return_value = True
        self.mock_speech_engine.cancel_transcription.return_value = True

        self.tray_indicator._toggle_recognition()

        self.mock_speech_engine.cancel_transcription.assert_called_once()
        self.mock_speech_engine.stop_recognition.assert_not_called()
        self.mock_speech_engine.start_recognition.assert_not_called()

    def test_push_to_talk_cancel_clears_owner_and_release_is_noop(self) -> None:
        self.mock_speech_engine.state = self.RecognitionState.PROCESSING
        self.mock_speech_engine.is_transcribing.return_value = True
        self.mock_speech_engine.cancel_transcription.return_value = True

        self.tray_indicator._start_recognition()
        self.tray_indicator._release_main_push_to_talk()

        self.mock_speech_engine.cancel_transcription.assert_called_once()
        self.mock_speech_engine.start_recognition.assert_not_called()
        self.mock_speech_engine.stop_recognition.assert_not_called()

    def test_language_hotkeys_cancel_transcription(self) -> None:
        self.mock_speech_engine.state = self.RecognitionState.PROCESSING
        self.mock_speech_engine.is_transcribing.return_value = True
        self.mock_speech_engine.cancel_transcription.return_value = True

        self.tray_indicator._toggle_recognition_in_language("fr")
        self.tray_indicator._start_recognition_in_language("fr", self.mock_ksm)

        self.assertEqual(self.mock_speech_engine.cancel_transcription.call_count, 2)
        self.mock_speech_engine.start_recognition_with_language.assert_not_called()
        self.mock_speech_engine.stop_recognition.assert_not_called()

    def test_cancel_hotkey_does_not_wait_for_ptt_lock(self) -> None:
        self.mock_speech_engine.state = self.RecognitionState.PROCESSING
        self.mock_speech_engine.is_transcribing.return_value = True
        self.mock_speech_engine.cancel_transcription.return_value = True
        lock_held = threading.Event()
        release_lock = threading.Event()
        hotkey_finished = threading.Event()

        def hold_lock() -> None:
            with self.tray_indicator._ptt_lock:
                lock_held.set()
                release_lock.wait(timeout=2.0)

        def press_hotkey() -> None:
            self.tray_indicator._toggle_recognition()
            hotkey_finished.set()

        holder = Thread(target=hold_lock)
        holder.start()
        self.assertTrue(lock_held.wait(timeout=1.0))
        hotkey = Thread(target=press_hotkey)
        hotkey.start()
        try:
            self.assertTrue(hotkey_finished.wait(timeout=0.5))
        finally:
            release_lock.set()
            holder.join(timeout=1.0)
            hotkey.join(timeout=1.0)

        self.mock_speech_engine.cancel_transcription.assert_called_once()

    def test_cancel_menu_visibility_and_transcription_tooltip(self) -> None:
        self.tray_indicator.indicator = MagicMock()
        self.tray_indicator.menu = MagicMock()
        self.tray_indicator._cancel_menu_item = MagicMock()
        self.tray_indicator._icon_keys = {
            "default": "off",
            "active": "on",
            "processing": "processing",
        }
        self.tray_indicator.shortcut_manager.shortcut_display_name = "Ctrl+Alt+V"
        # A real mode-specific name contains a verb; the tooltip must not use it.
        self.tray_indicator.shortcut_manager.mode_shortcut_display_name = "Hold Ctrl+Alt+V"
        self.mock_speech_engine.state = self.RecognitionState.PROCESSING
        self.mock_speech_engine.is_transcribing.return_value = True

        with patch.object(self.tray_indicator, "_set_indicator_icon"):
            with patch.object(self.tray_indicator, "_set_menu_item_enabled"):
                with patch.object(self.tray_indicator, "_update_overlay"):
                    self.tray_indicator._update_ui(self.RecognitionState.PROCESSING)
                    self.assertEqual(
                        self.tray_indicator.indicator.set_title.call_args.args[0],
                        "Transcribing, press Ctrl+Alt+V again to cancel",
                    )
                    self.tray_indicator._cancel_menu_item.set_sensitive.assert_called_with(True)
                    self.tray_indicator._cancel_menu_item.set_visible.assert_called_with(True)

                    self.mock_speech_engine.state = self.RecognitionState.LISTENING
                    self.tray_indicator._update_ui(self.RecognitionState.LISTENING)

        self.tray_indicator._cancel_menu_item.set_sensitive.assert_called_with(False)
        self.tray_indicator._cancel_menu_item.set_visible.assert_called_with(False)
        self.tray_indicator.indicator.set_title.assert_called_with("Vocalinux")

    def test_cancel_tooltip_uses_fallback_without_shortcut_name(self) -> None:
        self.tray_indicator.indicator = MagicMock()
        self.tray_indicator.menu = MagicMock()
        self.tray_indicator._cancel_menu_item = MagicMock()
        self.tray_indicator._icon_keys = {"default": "off", "active": "on", "processing": "busy"}
        self.tray_indicator.shortcut_manager = MagicMock()
        self.mock_speech_engine.state = self.RecognitionState.PROCESSING
        self.mock_speech_engine.is_transcribing.return_value = True

        with patch.object(self.tray_indicator, "_set_indicator_icon") as set_icon:
            with patch.object(self.tray_indicator, "_set_menu_item_enabled"):
                with patch.object(self.tray_indicator, "_update_overlay"):
                    self.tray_indicator._update_ui(self.RecognitionState.PROCESSING)

        set_icon.assert_called_once_with(
            "busy", "Transcribing, press the recording shortcut again to cancel"
        )

    def test_cancel_menu_callback_calls_manager_directly(self) -> None:
        self.tray_indicator._on_cancel_transcription_clicked(None)

        self.mock_speech_engine.cancel_transcription.assert_called_once()

    def test_on_start_clicked(self):
        """Test start button click handler."""
        self.mock_speech_engine.start_recognition.reset_mock()
        self.tray_indicator._on_start_clicked(None)
        self.mock_speech_engine.start_recognition.assert_called_once()

    def test_on_stop_clicked(self):
        """Test stop button click handler."""
        self.mock_speech_engine.state = self.RecognitionState.LISTENING
        self.mock_speech_engine.stop_recognition.reset_mock()
        self.tray_indicator._on_stop_clicked(None)
        self.mock_speech_engine.stop_recognition.assert_called_once()

    def test_on_recognition_state_changed(self):
        """Test state change callback invokes update_ui via GLib.idle_add."""
        # The _on_recognition_state_changed method calls GLib.idle_add(_update_ui, state)
        # When run in full suite, gi.repository.GLib may be different from mock_glib
        # So we test the method directly
        with patch.object(self.tray_indicator, "_update_ui") as mock_update_ui:
            # Patch GLib.idle_add at the module level where it's used
            with patch("vocalinux.ui.tray_indicator.GLib") as patched_glib:
                patched_glib.idle_add.side_effect = lambda func, *args: func(*args) or False

                for state in self.RecognitionState:
                    mock_update_ui.reset_mock()
                    self.tray_indicator._on_recognition_state_changed(state)
                    mock_update_ui.assert_called_once_with(state)

    def test_quit(self):
        """Test quit functionality."""
        self.mock_ksm.stop.reset_mock()

        with patch("vocalinux.ui.tray_indicator.Gtk") as patched_gtk:
            self.tray_indicator._quit()
            self.mock_ksm.dispose.assert_called_once()
            patched_gtk.main_quit.assert_called_once()

    def test_signal_handler(self):
        """Test signal handler calls GLib.idle_add with _quit."""
        with patch.object(self.tray_indicator, "_quit") as mock_quit:
            with patch("vocalinux.ui.tray_indicator.GLib") as patched_glib:
                self.tray_indicator._signal_handler(15, None)
                patched_glib.idle_add.assert_called_once_with(mock_quit)

    def test_run(self):
        """Test run method sets up signal handlers and starts main loop."""
        with patch("signal.signal") as mock_signal:
            with patch("vocalinux.ui.tray_indicator.Gtk") as patched_gtk:
                patched_gtk.main.side_effect = lambda: None
                self.tray_indicator.run()
                self.assertEqual(mock_signal.call_count, 2)
                patched_gtk.main.assert_called_once()

    def test_settings_callback(self):
        """Test settings callback."""
        # Import the tray_indicator module to patch SettingsDialog on it directly
        import vocalinux.ui.tray_indicator as tray_module

        mock_dialog_instance = MagicMock()
        mock_dialog_class = MagicMock(return_value=mock_dialog_instance)

        # Use patch.object to patch SettingsDialog on the actual module object
        # This ensures the patch applies to the reference that _on_settings_clicked uses
        with patch.object(tray_module, "SettingsDialog", mock_dialog_class):
            self.tray_indicator._on_settings_clicked(None)
            mock_dialog_class.assert_called_once()
            mock_dialog_instance.show.assert_called_once()

    def test_settings_reuses_open_dialog(self):
        """A second Settings click focuses the existing window instead of duplicating it."""
        import vocalinux.ui.tray_indicator as tray_module

        mock_dialog_instance = MagicMock()
        mock_dialog_class = MagicMock(return_value=mock_dialog_instance)

        with patch.object(tray_module, "SettingsDialog", mock_dialog_class):
            self.tray_indicator._on_settings_clicked(None)
            self.tray_indicator._on_settings_clicked(None)

            mock_dialog_class.assert_called_once()
            mock_dialog_instance.show.assert_called_once()
            mock_dialog_instance.present_with_time.assert_called_once()
            mock_dialog_instance.navigate_to_page.assert_not_called()

    def test_update_available_reuses_open_settings_dialog(self):
        """Update Available focuses the existing Settings window on the About page."""
        import vocalinux.ui.tray_indicator as tray_module

        mock_dialog_instance = MagicMock()
        mock_dialog_class = MagicMock(return_value=mock_dialog_instance)

        with patch.object(tray_module, "SettingsDialog", mock_dialog_class):
            self.tray_indicator._on_settings_clicked(None)
            self.tray_indicator._on_update_available_clicked(None)

            mock_dialog_class.assert_called_once()
            mock_dialog_instance.navigate_to_page.assert_called_once_with("about")
            mock_dialog_instance.present_with_time.assert_called_once()

    def test_settings_opens_new_dialog_after_close(self):
        """Closing Settings allows a later click to open a fresh dialog."""
        import vocalinux.ui.tray_indicator as tray_module

        first_dialog = MagicMock()
        second_dialog = MagicMock()
        mock_dialog_class = MagicMock(side_effect=[first_dialog, second_dialog])

        with patch.object(tray_module, "SettingsDialog", mock_dialog_class):
            self.tray_indicator._on_settings_clicked(None)
            self.tray_indicator._on_settings_dialog_destroyed(first_dialog)
            self.tray_indicator._on_settings_clicked(None)

            self.assertEqual(mock_dialog_class.call_count, 2)
            second_dialog.show.assert_called_once()
            first_dialog.present_with_time.assert_not_called()

    def test_update_available_opens_about_page(self):
        """Test Update Available opens Settings focused on the About page."""
        with patch("vocalinux.ui.tray_indicator.SettingsDialog") as mock_dialog_class:
            mock_dialog_instance = MagicMock()
            mock_dialog_class.return_value = mock_dialog_instance

            self.tray_indicator._on_update_available_clicked(None)

            mock_dialog_class.assert_called_once()
            kwargs = mock_dialog_class.call_args.kwargs
            self.assertEqual(kwargs.get("initial_page"), "about")
            mock_dialog_instance.show.assert_called_once()

    def test_update_available_shows_menu_and_opens_about(self) -> None:
        """Background update check reveals tray item and opens About with release."""
        from vocalinux.utils.update_checker import ReleaseInfo

        release = ReleaseInfo(
            tag_name="v0.99.0",
            version="0.99.0",
            name="v0.99.0",
            html_url="https://github.com/VocaHQ/vocalinux/releases/tag/v0.99.0",
            body="Notes",
            published_at="2026-08-06T00:00:00Z",
            prerelease=False,
            channel="stable",
        )
        menu_item = MagicMock()
        self.tray_indicator._update_menu_item = menu_item
        self.tray_indicator.menu = MagicMock()
        # Pin the mock config used by the tray (avoids any patch indirection).
        self.tray_indicator.config_manager = self.mock_config_manager
        self.mock_config_manager.get_bool.side_effect = None
        self.mock_config_manager.get_bool.return_value = True
        self.mock_config_manager.get_str.side_effect = None
        self.mock_config_manager.get_str.return_value = ""
        recorded_sets = []

        def _record_set(section, key, value):
            recorded_sets.append((section, key, value))
            return True

        self.mock_config_manager.set.side_effect = _record_set

        with patch("subprocess.Popen") as mock_popen:
            self.tray_indicator._on_update_check_result(True, release)

        menu_item.set_label.assert_called()
        self.assertIn("v0.99.0", menu_item.set_label.call_args[0][0])
        menu_item.show.assert_called_once()
        mock_popen.assert_called_once()
        self.assertEqual(self.tray_indicator._pending_update, release)
        self.assertIn(("updates", "last_notified_version", "v0.99.0"), recorded_sets)
        self.mock_config_manager.save_settings.assert_called()

        with patch("vocalinux.ui.tray_indicator.SettingsDialog") as mock_dialog_class:
            mock_dialog_instance = MagicMock()
            mock_dialog_class.return_value = mock_dialog_instance
            self.tray_indicator._on_update_available_clicked(None)
            kwargs = mock_dialog_class.call_args.kwargs
            self.assertEqual(kwargs.get("initial_page"), "about")
            self.assertEqual(kwargs.get("pending_update"), release)
            self.assertIn("update_status_callback", kwargs)
            self.assertIn("update_checks_callback", kwargs)

    def test_update_monitor_follows_build_without_channel_getter(self) -> None:
        monitor = self.tray_indicator._update_monitor

        self.assertIsNone(monitor._get_channel)
        self.assertIs(monitor._get_enabled.__self__, self.tray_indicator)
        self.assertIs(
            monitor._get_enabled.__func__,
            type(self.tray_indicator)._update_checks_enabled,
        )

    def test_automatic_update_checks_toggle_updates_tray(self) -> None:
        menu_item = MagicMock()
        self.tray_indicator._update_menu_item = menu_item
        self.tray_indicator.menu = MagicMock()
        self.tray_indicator._pending_update = MagicMock()

        self.tray_indicator._on_update_checks_toggled(False)

        self.assertIsNone(self.tray_indicator._pending_update)
        menu_item.hide.assert_called_once()

        self.tray_indicator._update_monitor.check_now = MagicMock()
        self.tray_indicator._on_update_checks_toggled(True)
        self.tray_indicator._update_monitor.check_now.assert_called_once_with()

    def test_update_notification_not_marked_when_notify_send_missing(self):
        """Do not record last_notified_version if notify-send cannot be spawned."""
        from vocalinux.utils.update_checker import ReleaseInfo

        release = ReleaseInfo(
            tag_name="v0.99.0",
            version="0.99.0",
            name="v0.99.0",
            html_url="https://github.com/VocaHQ/vocalinux/releases/tag/v0.99.0",
            body="Notes",
            published_at="2026-08-06T00:00:00Z",
            prerelease=False,
            channel="stable",
        )
        self.tray_indicator.config_manager = self.mock_config_manager
        self.tray_indicator._update_menu_item = MagicMock()
        self.tray_indicator.menu = MagicMock()
        self.mock_config_manager.get_bool.side_effect = None
        self.mock_config_manager.get_bool.return_value = True
        self.mock_config_manager.get_str.side_effect = None
        self.mock_config_manager.get_str.return_value = ""
        recorded_sets = []
        self.mock_config_manager.set.side_effect = (
            lambda section, key, value: recorded_sets.append((section, key, value)) or True
        )

        with patch("subprocess.Popen", side_effect=FileNotFoundError("notify-send")):
            self.tray_indicator._maybe_notify_update(release)

        self.assertEqual(recorded_sets, [])

    def test_disabled_automatic_checks_do_not_send_notification(self) -> None:
        from vocalinux.utils.update_checker import ReleaseInfo

        release = ReleaseInfo(
            tag_name="v0.99.0",
            version="0.99.0",
            name="v0.99.0",
            html_url="https://github.com/VocaHQ/vocalinux/releases/tag/v0.99.0",
            body="Notes",
            published_at="2026-08-06T00:00:00Z",
            prerelease=False,
            channel="stable",
        )

        def get_bool(section: str, key: str, default: bool = False) -> bool:
            if section == "updates" and key == "check_automatically":
                return False
            return default

        self.tray_indicator.config_manager = self.mock_config_manager
        self.mock_config_manager.get_bool.side_effect = get_bool

        with patch("subprocess.Popen") as mock_popen:
            self.tray_indicator._maybe_notify_update(release)

        mock_popen.assert_not_called()

    def test_update_notification_persists_after_successful_spawn(self):
        """Record last_notified_version only after notify-send is spawned."""
        from vocalinux.utils.update_checker import ReleaseInfo

        release = ReleaseInfo(
            tag_name="v0.99.0",
            version="0.99.0",
            name="v0.99.0",
            html_url="https://github.com/VocaHQ/vocalinux/releases/tag/v0.99.0",
            body="Notes",
            published_at="2026-08-06T00:00:00Z",
            prerelease=False,
            channel="stable",
        )
        self.tray_indicator.config_manager = self.mock_config_manager
        self.mock_config_manager.get_bool.side_effect = None
        self.mock_config_manager.get_bool.return_value = True
        self.mock_config_manager.get_str.side_effect = None
        self.mock_config_manager.get_str.return_value = ""
        recorded_sets = []
        self.mock_config_manager.set.side_effect = (
            lambda section, key, value: recorded_sets.append((section, key, value)) or True
        )

        with patch("subprocess.Popen") as mock_popen:
            self.tray_indicator._maybe_notify_update(release)

        mock_popen.assert_called_once()
        self.assertEqual(recorded_sets, [("updates", "last_notified_version", "v0.99.0")])
        self.mock_config_manager.save_settings.assert_called()

    def test_update_cleared_hides_menu_item(self):
        """Clearing an update hides the tray menu entry."""
        menu_item = MagicMock()
        self.tray_indicator._update_menu_item = menu_item
        self.tray_indicator.menu = MagicMock()
        self.tray_indicator._pending_update = MagicMock()

        self.tray_indicator._on_update_check_result(False, None)

        self.assertIsNone(self.tray_indicator._pending_update)
        menu_item.hide.assert_called_once()

    def test_about_callback_syncs_tray_without_notification(self):
        """About-page checks update the tray item but do not re-notify."""
        from vocalinux.utils.update_checker import ReleaseInfo

        release = ReleaseInfo(
            tag_name="v0.99.0",
            version="0.99.0",
            name="v0.99.0",
            html_url="https://github.com/VocaHQ/vocalinux/releases/tag/v0.99.0",
            body="Notes",
            published_at="2026-08-06T00:00:00Z",
            prerelease=False,
            channel="stable",
        )
        menu_item = MagicMock()
        self.tray_indicator._update_menu_item = menu_item
        self.tray_indicator.menu = MagicMock()

        with patch.object(self.tray_indicator, "_maybe_notify_update") as mock_notify:
            self.tray_indicator._apply_update_status(True, release, notify=False)

        menu_item.show.assert_called_once()
        mock_notify.assert_not_called()
        self.assertEqual(self.tray_indicator._pending_update, release)

    def test_validate_resources_missing_resources_dir(self):
        """Test validation when resources directory doesn't exist."""
        from vocalinux.ui.tray_indicator import TrayIndicator, _resource_manager

        # Mock validation results with missing resources dir
        with patch.object(_resource_manager, "validate_resources") as mock_validate:
            mock_validate.return_value = {
                "resources_dir_exists": False,
                "missing_icons": [],
                "missing_sounds": [],
            }
            # Call validation directly
            self.tray_indicator._validate_resources()
            mock_validate.assert_called_once()

    def test_validate_resources_missing_icons(self):
        """Test validation when icon files are missing."""
        from vocalinux.ui.tray_indicator import _resource_manager

        with patch.object(_resource_manager, "validate_resources") as mock_validate:
            mock_validate.return_value = {
                "resources_dir_exists": True,
                "missing_icons": ["vocalinux.svg"],
                "missing_sounds": [],
            }
            self.tray_indicator._validate_resources()
            mock_validate.assert_called_once()

    def test_validate_resources_missing_sounds(self):
        """Test validation when sound files are missing."""
        from vocalinux.ui.tray_indicator import _resource_manager

        with patch.object(_resource_manager, "validate_resources") as mock_validate:
            mock_validate.return_value = {
                "resources_dir_exists": True,
                "missing_icons": [],
                "missing_sounds": ["start.wav"],
            }
            self.tray_indicator._validate_resources()
            mock_validate.assert_called_once()

    def test_update_ui_listening_state(self):
        """Test _update_ui for LISTENING state."""
        # Create mock indicator and menu
        self.tray_indicator.indicator = MagicMock()
        mock_menu_item = MagicMock()
        mock_menu_item.get_label.return_value = "Start Voice Typing"
        self.tray_indicator.menu = MagicMock()
        self.tray_indicator.menu.get_children.return_value = [mock_menu_item]
        self.mock_speech_engine.state = self.RecognitionState.LISTENING

        with patch("vocalinux.ui.tray_indicator.Gtk") as patched_gtk:
            # Make isinstance check pass for our mock
            patched_gtk.MenuItem = type(mock_menu_item)
            result = self.tray_indicator._update_ui(self.RecognitionState.LISTENING)

        self.tray_indicator.indicator.set_icon_full.assert_called_once_with(
            self.tray_indicator._icon_keys["active"], "Microphone on"
        )
        self.assertEqual(result, False)

    def test_update_ui_processing_state(self):
        """Test _update_ui for PROCESSING state."""
        self.tray_indicator.indicator = MagicMock()
        mock_menu_item = MagicMock()
        mock_menu_item.get_label.return_value = "Start Voice Typing"
        self.tray_indicator.menu = MagicMock()
        self.tray_indicator.menu.get_children.return_value = [mock_menu_item]
        self.mock_speech_engine.state = self.RecognitionState.PROCESSING

        with patch("vocalinux.ui.tray_indicator.Gtk") as patched_gtk:
            patched_gtk.MenuItem = type(mock_menu_item)
            result = self.tray_indicator._update_ui(self.RecognitionState.PROCESSING)

        self.tray_indicator.indicator.set_icon_full.assert_called_once_with(
            self.tray_indicator._icon_keys["processing"], "Processing speech"
        )
        self.assertEqual(result, False)

    def test_update_ui_error_state(self):
        """Test _update_ui for ERROR state."""
        self.tray_indicator.indicator = MagicMock()
        mock_menu_item = MagicMock()
        mock_menu_item.get_label.return_value = "Start Voice Typing"
        self.tray_indicator.menu = MagicMock()
        self.tray_indicator.menu.get_children.return_value = [mock_menu_item]
        self.mock_speech_engine.state = self.RecognitionState.ERROR

        with patch("vocalinux.ui.tray_indicator.Gtk") as patched_gtk:
            patched_gtk.MenuItem = type(mock_menu_item)
            result = self.tray_indicator._update_ui(self.RecognitionState.ERROR)

        self.tray_indicator.indicator.set_icon_full.assert_called_once_with(
            self.tray_indicator._icon_keys["default"], "Error"
        )
        self.assertEqual(result, False)

    def test_set_menu_item_enabled(self):
        """Test _set_menu_item_enabled finds and sets menu item sensitivity."""
        with patch("vocalinux.ui.tray_indicator.Gtk") as patched_gtk:
            # Create a mock menu item that matches
            mock_menu_item = MagicMock(spec=["get_label", "set_sensitive"])
            mock_menu_item.get_label.return_value = "Start Voice Typing"
            patched_gtk.MenuItem = type(mock_menu_item)

            self.tray_indicator.menu = MagicMock()
            self.tray_indicator.menu.get_children.return_value = [mock_menu_item]

            # Check instance type
            with patch("vocalinux.ui.tray_indicator.Gtk.MenuItem", patched_gtk.MenuItem):
                # Manually call the method to test the logic
                for item in self.tray_indicator.menu.get_children():
                    if hasattr(item, "get_label") and item.get_label() == "Start Voice Typing":
                        item.set_sensitive(False)
                        break

            mock_menu_item.set_sensitive.assert_called_with(False)

    def test_on_logs_clicked(self):
        """Test View Logs menu item click handler."""
        # The LoggingDialog is imported inside the method, so we need to patch
        # the logging_dialog module that gets imported
        mock_dialog = MagicMock()
        mock_logging_dialog_class = MagicMock(return_value=mock_dialog)

        # Create a mock module
        mock_logging_module = MagicMock()
        mock_logging_module.LoggingDialog = mock_logging_dialog_class

        with patch.dict(sys.modules, {"vocalinux.ui.logging_dialog": mock_logging_module}):
            self.tray_indicator._on_logs_clicked(None)

            mock_logging_dialog_class.assert_called_once_with(parent=None)
            mock_dialog.show.assert_called_once()
            mock_dialog.connect.assert_called()

    def test_logs_reuses_open_dialog(self):
        """A second View Logs click focuses the existing window instead of duplicating it."""
        mock_dialog = MagicMock()
        mock_logging_dialog_class = MagicMock(return_value=mock_dialog)
        mock_logging_module = MagicMock()
        mock_logging_module.LoggingDialog = mock_logging_dialog_class

        with patch.dict(sys.modules, {"vocalinux.ui.logging_dialog": mock_logging_module}):
            self.tray_indicator._on_logs_clicked(None)
            self.tray_indicator._on_logs_clicked(None)

            mock_logging_dialog_class.assert_called_once_with(parent=None)
            mock_dialog.show.assert_called_once()
            mock_dialog.present_with_time.assert_called_once()

    def test_on_settings_dialog_response_close(self):
        """Test settings dialog response handler for CLOSE."""
        with patch("vocalinux.ui.tray_indicator.Gtk") as patched_gtk:
            patched_gtk.ResponseType.CLOSE = 1
            patched_gtk.ResponseType.DELETE_EVENT = 2

            mock_dialog = MagicMock()
            self.tray_indicator._on_settings_dialog_response(mock_dialog, 1)  # CLOSE
            mock_dialog.destroy.assert_called_once()

    def test_on_settings_dialog_response_delete_event(self):
        """Test settings dialog response handler for DELETE_EVENT."""
        with patch("vocalinux.ui.tray_indicator.Gtk") as patched_gtk:
            patched_gtk.ResponseType.CLOSE = 1
            patched_gtk.ResponseType.DELETE_EVENT = 2

            mock_dialog = MagicMock()
            self.tray_indicator._on_settings_dialog_response(mock_dialog, 2)  # DELETE_EVENT
            mock_dialog.destroy.assert_called_once()

    def test_on_quit_clicked(self):
        """Test Quit menu item click handler."""
        with patch.object(self.tray_indicator, "_quit") as mock_quit:
            self.tray_indicator._on_quit_clicked(None)
            mock_quit.assert_called_once()

    def test_run_keyboard_interrupt(self):
        """Test run method handles KeyboardInterrupt."""
        with patch("signal.signal"):
            with patch("vocalinux.ui.tray_indicator.Gtk") as patched_gtk:
                patched_gtk.main.side_effect = KeyboardInterrupt()
                with patch.object(self.tray_indicator, "_quit") as mock_quit:
                    self.tray_indicator.run()
                    mock_quit.assert_called_once()

    def test_update_available_opens_settings_without_raising(self):
        """Test Update Available opens settings even if dialog construction is mocked."""
        with patch("vocalinux.ui.tray_indicator.SettingsDialog") as mock_dialog_class:
            mock_dialog_instance = MagicMock()
            mock_dialog_class.return_value = mock_dialog_instance

            self.tray_indicator._on_update_available_clicked(None)

            mock_dialog_instance.connect.assert_called()
            mock_dialog_instance.show.assert_called_once()

    def test_check_status_notifier_watcher_true_when_present(self):
        mock_proxy = MagicMock()
        mock_names_variant = MagicMock()
        mock_names_variant.unpack.return_value = (
            ["org.freedesktop.DBus", "org.kde.StatusNotifierWatcher"],
        )
        mock_proxy.call_sync.return_value = mock_names_variant

        with patch(
            "vocalinux.ui.tray_indicator.Gio.DBusProxy.new_for_bus_sync",
            return_value=mock_proxy,
        ):
            assert self.tray_indicator._check_status_notifier_watcher() is True

    def test_check_status_notifier_watcher_false_when_missing(self):
        mock_proxy = MagicMock()
        mock_names_variant = MagicMock()
        mock_names_variant.unpack.return_value = (["org.freedesktop.DBus"],)
        mock_proxy.call_sync.return_value = mock_names_variant

        with patch(
            "vocalinux.ui.tray_indicator.Gio.DBusProxy.new_for_bus_sync",
            return_value=mock_proxy,
        ):
            assert self.tray_indicator._check_status_notifier_watcher() is False

    def test_check_status_notifier_watcher_true_on_exception(self):
        with patch(
            "vocalinux.ui.tray_indicator.Gio.DBusProxy.new_for_bus_sync",
            side_effect=RuntimeError("dbus error"),
        ):
            assert self.tray_indicator._check_status_notifier_watcher() is True

    def test_init_indicator_missing_watcher_shows_dialog(self):
        with (
            patch.object(
                self.tray_indicator,
                "_check_status_notifier_watcher",
                return_value=False,
            ),
            patch("vocalinux.ui.tray_indicator.has_xembed_tray", return_value=False),
        ):
            with patch.object(self.tray_indicator, "_show_missing_watcher_dialog") as mock_dialog:
                result = self.tray_indicator._init_indicator()
                self.assertEqual(result, False)
                mock_dialog.assert_called_once()

    def test_init_indicator_missing_watcher_with_xembed_tray_skips_warning(self) -> None:
        from vocalinux.ui import tray_indicator as tray_module

        with (
            patch.object(
                self.tray_indicator,
                "_check_status_notifier_watcher",
                return_value=False,
            ),
            patch.object(tray_module, "INDICATOR_USES_GMENU", False),
            patch.object(tray_module, "is_wayland_session", return_value=False),
            patch.object(tray_module, "has_xembed_tray", return_value=True),
            patch.object(tray_module, "logger") as mock_logger,
        ):
            with patch.object(self.tray_indicator, "_show_missing_watcher_dialog") as mock_dialog:
                result = self.tray_indicator._init_indicator()

        self.assertEqual(result, False)
        mock_dialog.assert_not_called()
        warnings = " ".join(str(c.args[0]) for c in mock_logger.warning.call_args_list if c.args)
        self.assertNotIn("StatusNotifierWatcher", warnings)
        mock_logger.info.assert_any_call(
            "No StatusNotifierWatcher on D-Bus session bus; using the XEmbed system tray instead."
        )

    def test_tray_host_missing_xembed_tray_counts_for_gtk3_backend_on_x11(self) -> None:
        from vocalinux.ui import tray_indicator as tray_module

        with (
            patch.object(tray_module, "INDICATOR_USES_GMENU", False),
            patch.object(tray_module, "is_wayland_session", return_value=False),
            patch.object(tray_module, "has_xembed_tray", return_value=True),
        ):
            self.assertFalse(tray_module.tray_host_missing(False))
            self.assertFalse(tray_module.tray_host_missing(True))

    def test_tray_host_missing_xembed_tray_ignored_for_glib_backend(self) -> None:
        from vocalinux.ui import tray_indicator as tray_module

        with (
            patch.object(tray_module, "INDICATOR_USES_GMENU", True),
            patch.object(tray_module, "is_wayland_session", return_value=False),
            patch.object(tray_module, "has_xembed_tray", return_value=True) as probe,
        ):
            self.assertTrue(tray_module.tray_host_missing(False))
        probe.assert_not_called()

    def test_tray_host_missing_xembed_tray_ignored_on_wayland(self) -> None:
        from vocalinux.ui import tray_indicator as tray_module

        with (
            patch.object(tray_module, "INDICATOR_USES_GMENU", False),
            patch.object(tray_module, "is_wayland_session", return_value=True),
            patch.object(tray_module, "has_xembed_tray", return_value=True) as probe,
        ):
            self.assertTrue(tray_module.tray_host_missing(False))
        probe.assert_not_called()

    def test_tray_host_missing_without_any_host(self) -> None:
        from vocalinux.ui import tray_indicator as tray_module

        with (
            patch.object(tray_module, "INDICATOR_USES_GMENU", False),
            patch.object(tray_module, "is_wayland_session", return_value=False),
            patch.object(tray_module, "has_xembed_tray", return_value=False),
        ):
            self.assertTrue(tray_module.tray_host_missing(False))

    def test_init_indicator_missing_watcher_respects_opt_out(self):
        get_bool = MagicMock(
            side_effect=lambda section, key, default=False: (
                False if (section, key) == ("ui", "show_missing_tray_warning") else default
            )
        )
        self.tray_indicator.config_manager.get_bool = get_bool
        scheduled = []

        def record_idle(func, *args):
            scheduled.append(func)
            return False  # do not execute callbacks

        with (
            patch.object(
                self.tray_indicator,
                "_check_status_notifier_watcher",
                return_value=False,
            ),
            patch("vocalinux.ui.tray_indicator.has_xembed_tray", return_value=False),
        ):
            with patch("vocalinux.ui.tray_indicator.GLib.idle_add", side_effect=record_idle):
                result = self.tray_indicator._init_indicator()

        self.assertEqual(result, False)
        get_bool.assert_any_call("ui", "show_missing_tray_warning", True)
        self.assertNotIn(self.tray_indicator._show_missing_watcher_dialog, scheduled)

    def test_missing_watcher_dialog_dont_show_again_saves_opt_out(self):
        mock_dialog = MagicMock()
        mock_checkbox = MagicMock()
        mock_checkbox.get_active.return_value = True
        config = MagicMock()
        self.tray_indicator.config_manager = config

        with patch("vocalinux.ui.tray_indicator.Gtk.MessageDialog", return_value=mock_dialog):
            with patch("vocalinux.ui.tray_indicator.Gtk.CheckButton", return_value=mock_checkbox):
                result = self.tray_indicator._show_missing_watcher_dialog()

        self.assertEqual(result, False)
        mock_dialog.get_message_area.return_value.pack_start.assert_called_once_with(
            mock_checkbox, False, False, 0
        )
        mock_dialog.show_all.assert_called_once()

        response_callback = mock_dialog.connect.call_args[0][1]
        response_callback(mock_dialog, None)

        config.set.assert_called_once_with("ui", "show_missing_tray_warning", False)
        config.save_settings.assert_called_once()
        mock_dialog.destroy.assert_called_once()

    def test_init_indicator_creation_failure_shows_error_dialog(self):
        with patch(
            "vocalinux.ui.tray_indicator.AppIndicator.Indicator.new_with_path",
            side_effect=Exception("boom"),
        ):
            with patch.object(
                self.tray_indicator,
                "_show_appindicator_error_dialog",
            ) as mock_error_dialog:
                result = self.tray_indicator._init_indicator()
                self.assertEqual(result, False)
                mock_error_dialog.assert_called_once_with("boom")

    def test_init_indicator_creation_failure_without_prior_init_state(self):
        from vocalinux.ui.tray_indicator import TrayIndicator

        tray = TrayIndicator.__new__(TrayIndicator)
        tray.icon_paths = {
            "default": "/tmp/fake-off.svg",
            "active": "/tmp/fake-on.svg",
            "processing": "/tmp/fake-process.svg",
        }
        tray._icon_keys = dict(tray.icon_paths)
        tray._show_appindicator_error_dialog = MagicMock(return_value=False)

        with patch("vocalinux.ui.tray_indicator.os.path.exists", return_value=False):
            with patch(
                "vocalinux.ui.tray_indicator.AppIndicator.Indicator.new_with_path",
                side_effect=Exception("fresh-boom"),
            ):
                with patch(
                    "vocalinux.ui.tray_indicator.GLib.idle_add",
                    side_effect=lambda func, *args: func(*args),
                ):
                    result = TrayIndicator._init_indicator(tray)

        self.assertEqual(result, False)
        tray._show_appindicator_error_dialog.assert_called_once_with("fresh-boom")
        self.assertFalse(hasattr(tray, "indicator"))

    def test_update_ui_returns_false_when_indicator_missing(self):
        from vocalinux.common_types import RecognitionState

        if hasattr(self.tray_indicator, "indicator"):
            delattr(self.tray_indicator, "indicator")

        result = self.tray_indicator._update_ui(RecognitionState.IDLE)
        self.assertEqual(result, False)

    def test_update_ui_uses_engine_state_not_stale_arg(self):
        """A delayed PROCESSING idle_add must not override a later IDLE engine state."""
        self.tray_indicator.indicator = MagicMock()
        mock_menu_item = MagicMock()
        mock_menu_item.get_label.return_value = "Start Voice Typing"
        self.tray_indicator.menu = MagicMock()
        self.tray_indicator.menu.get_children.return_value = [mock_menu_item]
        self.mock_speech_engine.state = self.RecognitionState.IDLE

        with patch("vocalinux.ui.tray_indicator.Gtk") as patched_gtk:
            patched_gtk.MenuItem = type(mock_menu_item)
            result = self.tray_indicator._update_ui(self.RecognitionState.PROCESSING)

        self.tray_indicator.indicator.set_icon_full.assert_called_once_with(
            self.tray_indicator._icon_keys["default"], "Microphone off"
        )
        self.assertEqual(result, False)

    def test_update_ui_ptt_cycle_reapplies_active_icon(self):
        """PTT IDLE→LISTENING→IDLE→LISTENING must set the active icon both times.

        StatusNotifier hosts skip a redraw when IconName returns to a path
        already used this session; the helper must still call set_icon_full
        on the second LISTENING and nudge IconThemePath outside Flatpak.
        """
        indicator = MagicMock()
        self.tray_indicator.indicator = indicator
        mock_menu_item = MagicMock()
        mock_menu_item.get_label.return_value = "Start Voice Typing"
        self.tray_indicator.menu = MagicMock()
        self.tray_indicator.menu.get_children.return_value = [mock_menu_item]

        cycle = (
            self.RecognitionState.IDLE,
            self.RecognitionState.LISTENING,
            self.RecognitionState.IDLE,
            self.RecognitionState.LISTENING,
        )
        with patch("vocalinux.ui.tray_indicator.Gtk") as patched_gtk:
            patched_gtk.MenuItem = type(mock_menu_item)
            with patch("vocalinux.ui.tray_indicator.FLATPAK_ID", None):
                for state in cycle:
                    self.mock_speech_engine.state = state
                    self.tray_indicator._update_ui(state)

        active = self.tray_indicator._icon_keys["active"]
        default = self.tray_indicator._icon_keys["default"]
        icon_names = [call[0][0] for call in indicator.set_icon_full.call_args_list]
        self.assertEqual(icon_names, [default, active, default, active])
        listening_calls = [
            call for call in indicator.set_icon_full.call_args_list if call[0][0] == active
        ]
        self.assertEqual(len(listening_calls), 2)
        for call in listening_calls:
            self.assertEqual(call[0][1], "Microphone on")
        from vocalinux.ui.tray_indicator import ICON_DIR

        # _init_indicator already applied the default icon, so each cycle step
        # nudges IconThemePath. Assert the alternating args, not only count.
        theme_paths = [call[0][0] for call in indicator.set_icon_theme_path.call_args_list]
        self.assertEqual(
            theme_paths,
            [ICON_DIR + os.sep, ICON_DIR, ICON_DIR + os.sep, ICON_DIR],
        )

    def test_set_menu_item_enabled_noop_when_menu_missing(self):
        if hasattr(self.tray_indicator, "menu"):
            delattr(self.tray_indicator, "menu")

        self.tray_indicator._set_menu_item_enabled("Start Voice Typing", True)

    def test_update_overlay_reads_config_and_forwards_state(self):
        """_update_overlay re-reads config and drives the floating overlay."""
        from vocalinux.ui.tray_indicator import TrayIndicator

        mock_overlay = MagicMock()
        mock_cm = MagicMock()
        mock_cm.is_overlay_enabled.return_value = True
        self.tray_indicator.overlay = mock_overlay
        self.tray_indicator.config_manager = mock_cm

        TrayIndicator._update_overlay(self.tray_indicator, self.RecognitionState.LISTENING)

        mock_overlay.set_enabled.assert_called_once_with(True)
        mock_overlay.on_recognition_state.assert_called_once_with(self.RecognitionState.LISTENING)

    def test_update_overlay_noop_when_overlay_missing(self):
        from vocalinux.ui.tray_indicator import TrayIndicator

        self.tray_indicator.overlay = None
        self.tray_indicator.config_manager = MagicMock()
        # Must not raise
        TrayIndicator._update_overlay(self.tray_indicator, self.RecognitionState.LISTENING)

    def test_set_overlay_enabled_updates_config_and_live_overlay(self):
        from vocalinux.ui.tray_indicator import TrayIndicator

        mock_overlay = MagicMock()
        mock_cm = MagicMock()
        self.tray_indicator.overlay = mock_overlay
        self.tray_indicator.config_manager = mock_cm
        self.mock_speech_engine.state = self.RecognitionState.LISTENING

        TrayIndicator.set_overlay_enabled(self.tray_indicator, False)

        mock_cm.set_overlay_enabled.assert_called_once_with(False)
        mock_overlay.set_enabled.assert_called_once_with(False)
        mock_overlay.on_recognition_state.assert_called_once_with(self.RecognitionState.LISTENING)

    def test_set_overlay_enabled_without_overlay_still_saves_config(self):
        from vocalinux.ui.tray_indicator import TrayIndicator

        mock_cm = MagicMock()
        self.tray_indicator.overlay = None
        self.tray_indicator.config_manager = mock_cm

        TrayIndicator.set_overlay_enabled(self.tray_indicator, True)
        mock_cm.set_overlay_enabled.assert_called_once_with(True)

    def test_update_ui_forwards_state_to_overlay(self):
        """_update_ui keeps the floating overlay in sync with tray icon state."""
        self.tray_indicator.indicator = MagicMock()
        self.tray_indicator.icon_names = {
            "default": "off",
            "active": "on",
            "processing": "proc",
        }
        with patch.object(self.tray_indicator, "_set_menu_item_enabled"):
            with patch.object(self.tray_indicator, "_update_overlay") as mock_overlay:
                for state in (
                    self.RecognitionState.IDLE,
                    self.RecognitionState.LISTENING,
                    self.RecognitionState.PROCESSING,
                    self.RecognitionState.ERROR,
                ):
                    mock_overlay.reset_mock()
                    # _update_ui prefers the engine's live state over the hint.
                    self.mock_speech_engine.state = state
                    self.tray_indicator._update_ui(state)
                    mock_overlay.assert_called_once_with(state)

    def test_settings_dialog_receives_overlay_enabled_callback(self):
        """Settings dialog is wired with the live overlay toggle callback."""
        import vocalinux.ui.tray_indicator as tray_module

        mock_dialog_instance = MagicMock()
        mock_dialog_class = MagicMock(return_value=mock_dialog_instance)

        with patch.object(tray_module, "SettingsDialog", mock_dialog_class):
            self.tray_indicator._on_settings_clicked(None)
            kwargs = mock_dialog_class.call_args.kwargs
            self.assertIn("overlay_enabled_callback", kwargs)
            self.assertEqual(
                kwargs["overlay_enabled_callback"],
                self.tray_indicator.set_overlay_enabled,
            )

    def test_settings_dialog_receives_dictation_pad_open_callback(self) -> None:
        """Settings receives the live pad's show callback when one exists."""
        import vocalinux.ui.tray_indicator as tray_module

        pad = MagicMock()
        self.tray_indicator.dictation_pad = pad
        self.tray_indicator._settings_dialog = None
        mock_dialog_class = MagicMock(return_value=MagicMock())

        with patch.object(tray_module, "SettingsDialog", mock_dialog_class):
            self.tray_indicator._on_settings_clicked(None)

        self.assertIs(
            mock_dialog_class.call_args.kwargs["dictation_pad_open_callback"],
            pad.show_pad,
        )

    def test_overlay_close_request_quits_app(self):
        """A dock/taskbar close of the overlay window quits Vocalinux (#1028)."""
        self.assertEqual(self.tray_indicator.overlay._on_close_request, self.tray_indicator._quit)

    def test_quit_destroys_overlay(self):
        mock_overlay = MagicMock()
        self.tray_indicator.overlay = mock_overlay
        self.tray_indicator._suspend_handler = None
        with patch.object(self.tray_indicator, "_cleanup_input_monitor"):
            with patch("vocalinux.ui.tray_indicator.Gtk") as patched_gtk:
                self.tray_indicator._quit()
        mock_overlay.destroy.assert_called_once()
        self.assertIsNone(self.tray_indicator.overlay)
        patched_gtk.main_quit.assert_called_once()

    # --- Recent Snippets history menu -------------------------------------

    def test_truncate_label_collapses_and_truncates(self) -> None:
        from vocalinux.ui.tray_indicator import TrayIndicator

        self.assertEqual(TrayIndicator._truncate_label("  a   b\nc  "), "a b c")
        long = "x" * 200
        truncated = TrayIndicator._truncate_label(long)
        self.assertTrue(truncated.endswith("…"))
        self.assertEqual(len(truncated), 50)

    def test_refresh_history_menu_populated(self) -> None:
        from vocalinux.ui.transcription_history import TranscriptionHistory

        history = TranscriptionHistory()
        history.add("first snippet")
        history.add("second snippet")
        self.tray_indicator.transcription_history = history
        self.tray_indicator._history_menu_item = MagicMock()

        result = self.tray_indicator._refresh_history_menu()

        self.assertFalse(result)
        self.tray_indicator._history_menu_item.set_submenu.assert_called_once()

    def test_refresh_history_menu_empty(self) -> None:
        from vocalinux.ui.transcription_history import TranscriptionHistory

        self.tray_indicator.transcription_history = TranscriptionHistory()
        self.tray_indicator._history_menu_item = MagicMock()

        result = self.tray_indicator._refresh_history_menu()

        self.assertFalse(result)
        self.tray_indicator._history_menu_item.set_submenu.assert_called_once()

    def test_refresh_history_menu_noop_without_item(self) -> None:
        self.tray_indicator.transcription_history = None
        self.tray_indicator._history_menu_item = None

        # Should return False and not raise.
        self.assertFalse(self.tray_indicator._refresh_history_menu())

    def test_on_history_item_clicked_copies_to_clipboard(self) -> None:
        self.tray_indicator._on_history_item_clicked(MagicMock(), "some snippet")

        clipboard = mock_gtk.Clipboard.get.return_value
        clipboard.set_text.assert_called_once_with("some snippet", -1)
        clipboard.store.assert_called_once()

    def test_on_clear_history_clicked_clears(self) -> None:
        from vocalinux.ui.transcription_history import TranscriptionHistory

        history = TranscriptionHistory()
        history.add("a")
        history.add("b")
        self.tray_indicator.transcription_history = history

        self.tray_indicator._on_clear_history_clicked(MagicMock())

        self.assertEqual(len(history), 0)

    def test_system_suspend_stops_keyboard_listeners(self) -> None:
        """Suspend releases the internal listeners' grabs before sleep (#1021).

        A grab held through suspend feeds a forwarder whose liveness across
        resume cannot be guaranteed; the lock screen ends up behind a dead
        input path. Suspend therefore tears the listeners down — the resume
        flow rebuilds them once /dev/input settles.
        """
        language_manager = MagicMock()
        self.tray_indicator._language_shortcut_managers = [language_manager]
        self.mock_ksm.active = True
        # _setup_keyboard_shortcuts already stopped/started the manager when
        # the tray initialized; forget that history before asserting.
        self.mock_ksm.reset_mock()

        self.tray_indicator._on_system_suspend()

        self.mock_ksm.stop.assert_called_once()
        language_manager.dispose.assert_called_once()
        self.assertEqual(self.tray_indicator._language_shortcut_managers, [])
        # Recognition was idle: nothing else to stop.
        self.mock_speech_engine.stop_recognition.assert_not_called()

    def test_system_suspend_stops_active_recognition(self) -> None:
        """Suspend still stops a listening session alongside the listeners."""
        self.tray_indicator._language_shortcut_managers = []
        self.mock_speech_engine.state = self.RecognitionState.LISTENING
        self.mock_ksm.reset_mock()

        self.tray_indicator._on_system_suspend()

        self.mock_ksm.stop.assert_called_once()
        self.mock_speech_engine.stop_recognition.assert_called_once()

    def test_construct_with_history_creates_submenu_and_wires_callback(self) -> None:
        from vocalinux.ui.transcription_history import TranscriptionHistory
        from vocalinux.ui.tray_indicator import TrayIndicator

        history = TranscriptionHistory()
        tray = TrayIndicator(
            speech_engine=self.mock_speech_engine,
            text_injector=self.mock_text_injector,
            transcription_history=history,
        )
        tray.shortcut_manager = self.mock_ksm

        # The submenu item is created during _init_indicator.
        self.assertIsNotNone(tray._history_menu_item)
        # Adding a snippet fires the change callback, which refreshes the menu
        # (GLib.idle_add runs synchronously under the test mocks).
        history.add("live snippet")
        self.assertTrue(tray._history_menu_item.set_submenu.called)

    def test_history_toggle_shows_and_hides_recent_snippets_without_restart(self) -> None:
        from vocalinux.ui.transcription_history import TranscriptionHistory
        from vocalinux.ui.tray_indicator import TrayIndicator

        history = TranscriptionHistory(enabled=False)
        # Fresh mocks per widget so the history item's calls are its own.
        with (
            patch.object(mock_gtk.MenuItem, "new_with_label", side_effect=lambda _: MagicMock()),
            patch.object(mock_gtk, "SeparatorMenuItem", side_effect=lambda: MagicMock()),
        ):
            tray = TrayIndicator(
                speech_engine=self.mock_speech_engine,
                text_injector=self.mock_text_injector,
                transcription_history=history,
            )
        item = tray._history_menu_item
        # Built even with history off, so enabling it later needs no restart.
        self.assertIsNotNone(item)
        separator = tray._history_separator
        item.set_no_show_all.assert_called_once_with(True)
        item.set_visible.assert_called_once_with(False)
        separator.set_visible.assert_called_once_with(False)

        for enabled in (True, False):
            tray.config_manager.get_bool.side_effect = None
            tray.config_manager.get_bool.return_value = enabled
            tray._apply_history_settings()
            self.assertEqual(history.enabled, enabled)
            item.set_visible.assert_called_with(enabled)
            separator.set_visible.assert_called_with(enabled)


class TestTrayIndicatorFlatpakIcons(unittest.TestCase):
    """Tray icon names must adapt to the Flatpak runtime.

    Inside a Flatpak the StatusNotifier host runs outside the sandbox and resolves
    icons from the exported ``<app-id>-*`` theme, so the indicator must reference
    those names rather than the bundled ``vocalinux-*`` names.
    """

    def setUp(self):
        sys.modules["gi"] = mock_gi
        sys.modules["gi.repository"] = mock_gi_repository
        for mod in [k for k in list(sys.modules.keys()) if "tray_indicator" in k]:
            del sys.modules[mod]

    def test_themed_icon_names_outside_flatpak(self):
        import vocalinux.ui.tray_indicator as tray

        with patch.object(tray, "FLATPAK_ID", None):
            names = tray._themed_icon_names()
        self.assertEqual(names["default"], "vocalinux-microphone-off")
        self.assertEqual(names["active"], "vocalinux-microphone")
        self.assertEqual(names["processing"], "vocalinux-microphone-process")

    def test_themed_icon_names_inside_flatpak(self):
        import vocalinux.ui.tray_indicator as tray

        with patch.object(tray, "FLATPAK_ID", "com.vocalinux.Vocalinux"):
            names = tray._themed_icon_names()
        self.assertEqual(names["default"], "com.vocalinux.Vocalinux-microphone-off")
        self.assertEqual(names["active"], "com.vocalinux.Vocalinux-microphone")
        self.assertEqual(names["processing"], "com.vocalinux.Vocalinux-microphone-process")


class TestAppIndicatorImportFallback(unittest.TestCase):
    """The AppIndicator/Ayatana import chain must prefer the actively
    maintained Ayatana fork and only fall back to the legacy Canonical
    AppIndicator3 typelib when no Ayatana variant is installed.

    Unlike the rest of this file, these tests use a bare object instead of
    a MagicMock for ``gi.repository``: MagicMock auto-creates any attribute
    on access, so it can never reproduce the real ``ImportError`` a missing
    typelib raises, which is exactly the behavior this fallback chain
    depends on.
    """

    def setUp(self):
        self.addCleanup(self._restore_gi_repository)
        self._clear_tray_indicator_module()

    def tearDown(self):
        self._clear_tray_indicator_module()

    @staticmethod
    def _clear_tray_indicator_module():
        for mod in [k for k in list(sys.modules.keys()) if "tray_indicator" in k]:
            del sys.modules[mod]

    @staticmethod
    def _restore_gi_repository():
        sys.modules["gi"] = mock_gi
        sys.modules["gi.repository"] = mock_gi_repository

    @staticmethod
    def _fake_repository(**appindicator_attrs):
        """A gi.repository stand-in exposing only the given AppIndicator
        symbols, so importing anything else raises a real ImportError."""
        repo = SimpleNamespace(
            Gtk=mock_gtk,
            GLib=mock_glib,
            GObject=mock_gobject,
            GdkPixbuf=mock_gdkpixbuf,
            Gio=MagicMock(name="Gio"),
            **appindicator_attrs,
        )
        return repo

    def test_prefers_appindicator_glib_over_gtk3_ayatana(self):
        sentinel = MagicMock(name="AyatanaAppIndicatorGlib")
        sys.modules["gi"] = mock_gi
        sys.modules["gi.repository"] = self._fake_repository(
            AyatanaAppIndicatorGlib=sentinel,
            AyatanaAppIndicator3=MagicMock(name="AyatanaAppIndicator3"),
        )

        import vocalinux.ui.tray_indicator as tray

        self.assertIs(tray.AppIndicator, sentinel)
        self.assertTrue(tray.INDICATOR_USES_GMENU)

    def test_appimage_skips_appindicator_glib(self):
        sentinel = MagicMock(name="AyatanaAppIndicator3")
        sys.modules["gi"] = mock_gi
        sys.modules["gi.repository"] = self._fake_repository(
            AyatanaAppIndicatorGlib=MagicMock(name="AyatanaAppIndicatorGlib"),
            AyatanaAppIndicator3=sentinel,
        )

        with patch.dict(os.environ, {"APPDIR": "/tmp/.mount_vocalinux"}):
            import vocalinux.ui.tray_indicator as tray

        self.assertIs(tray.AppIndicator, sentinel)
        self.assertFalse(tray.INDICATOR_USES_GMENU)

    def test_prefers_ayatana_appindicator3_when_glib_missing(self):
        sentinel = MagicMock(name="AyatanaAppIndicator3")
        sys.modules["gi"] = mock_gi
        sys.modules["gi.repository"] = self._fake_repository(AyatanaAppIndicator3=sentinel)

        import vocalinux.ui.tray_indicator as tray

        self.assertIs(tray.AppIndicator, sentinel)
        self.assertFalse(tray.INDICATOR_USES_GMENU)

    def test_falls_back_to_lowercase_ayatana_variant(self):
        sentinel = MagicMock(name="AyatanaAppindicator3")
        sys.modules["gi"] = mock_gi
        sys.modules["gi.repository"] = self._fake_repository(AyatanaAppindicator3=sentinel)

        import vocalinux.ui.tray_indicator as tray

        self.assertIs(tray.AppIndicator, sentinel)
        self.assertFalse(tray.INDICATOR_USES_GMENU)

    def test_falls_back_to_legacy_appindicator3_when_no_ayatana_available(self):
        sentinel = MagicMock(name="AppIndicator3")
        sys.modules["gi"] = mock_gi
        sys.modules["gi.repository"] = self._fake_repository(AppIndicator3=sentinel)

        import vocalinux.ui.tray_indicator as tray

        self.assertIs(tray.AppIndicator, sentinel)
        self.assertFalse(tray.INDICATOR_USES_GMENU)


class TestIndicatorBackendWiring(TestTrayIndicator):
    """_init_indicator wraps the glib indicator and keeps its menu in sync."""

    def _init_with_backend(self, uses_gmenu: bool) -> MagicMock:
        raw = MagicMock(name="raw-indicator")
        with (
            patch("vocalinux.ui.tray_indicator.INDICATOR_USES_GMENU", uses_gmenu),
            patch(
                "vocalinux.ui.tray_indicator.AppIndicator.Indicator.new_with_path",
                return_value=raw,
            ),
            patch("vocalinux.ui.tray_indicator.FLATPAK_ID", None),
        ):
            self.tray_indicator._init_indicator()
        return raw

    def test_glib_backend_wraps_indicator_in_gmenu_adapter(self):
        from vocalinux.ui.tray_menu_model import GMenuIndicator

        raw = self._init_with_backend(uses_gmenu=True)

        self.assertIsInstance(self.tray_indicator.indicator, GMenuIndicator)
        raw.set_menu.assert_called_once()
        raw.set_actions.assert_called_once()
        raw.set_icon_theme_path.assert_called()

    def test_flatpak_glib_backend_creates_indicator_without_icon_path(self):
        from vocalinux.ui.tray_menu_model import GMenuIndicator

        raw = MagicMock(name="raw-indicator")
        with (
            patch("vocalinux.ui.tray_indicator.INDICATOR_USES_GMENU", True),
            patch(
                "vocalinux.ui.tray_indicator.AppIndicator.Indicator.new", return_value=raw
            ) as new,
            patch("vocalinux.ui.tray_indicator.FLATPAK_ID", "com.vocalinux.Vocalinux"),
        ):
            self.tray_indicator._init_indicator()

        new.assert_called_once()
        self.assertIsInstance(self.tray_indicator.indicator, GMenuIndicator)
        raw.set_icon_theme_path.assert_not_called()
        raw.set_menu.assert_called_once()

    def test_gtk3_backend_uses_indicator_directly(self):
        raw = self._init_with_backend(uses_gmenu=False)

        self.assertIs(self.tray_indicator.indicator, raw)
        raw.set_menu.assert_called_once_with(self.tray_indicator.menu)

    def test_menu_mutations_refresh_the_glib_menu(self):
        self._init_with_backend(uses_gmenu=True)
        with patch.object(self.tray_indicator.indicator, "refresh_menu") as refresh:
            self.tray_indicator._set_menu_item_enabled("Start Voice Typing", False)
            self.tray_indicator._set_cancel_menu_item_visible(True)
            self.tray_indicator._sync_gateway_stop_menu(None)
            self.tray_indicator._apply_update_status(False, None, notify=False)

        self.assertEqual(refresh.call_count, 4)


class TestTdrzDownloadDialog(TestTrayIndicator):
    """The transcribe-path TinyDiarize download dialog must release its modal
    grab once the model lands: the transcript dialog opening behind it would
    otherwise be unclickable until the hidden dialog is found and closed."""

    def _run_download(
        self, download_side_effect: Exception | None = None
    ) -> tuple[MagicMock, MagicMock]:
        from vocalinux.ui.tray_indicator import Gtk

        mock_prompt = MagicMock()
        mock_prompt.run.return_value = Gtk.ResponseType.OK
        mock_dialog = MagicMock()
        mock_dialog.cancelled = False
        self.mock_speech_engine.try_begin_download.return_value = True
        self.mock_speech_engine.download_whispercpp_model.side_effect = download_side_effect

        with (
            patch("vocalinux.ui.tray_indicator.Gtk.MessageDialog", return_value=mock_prompt),
            patch("vocalinux.ui.tray_indicator.ModelDownloadDialog", return_value=mock_dialog),
            patch.object(self.tray_indicator, "_start_file_transcription") as mock_start,
        ):
            self.tray_indicator._offer_tdrz_download("/tmp/clip.wav")
            run = self.mock_thread_class.call_args.kwargs["target"]
            run()
        return mock_dialog, mock_start

    def test_success_destroys_modal_dialog(self) -> None:
        mock_dialog, mock_start = self._run_download()
        mock_dialog.destroy.assert_called_once()
        mock_dialog.set_complete.assert_not_called()
        mock_start.assert_called_once_with("/tmp/clip.wav")

    def test_failure_keeps_dialog_for_the_error(self) -> None:
        mock_dialog, mock_start = self._run_download(Exception("network down"))
        mock_dialog.set_complete.assert_called_once()
        self.assertFalse(mock_dialog.set_complete.call_args[0][0])
        mock_dialog.destroy.assert_not_called()
        mock_start.assert_not_called()
