"""
Tests for snap microphone selection through PulseAudio sources (issue #1011)
and the snap's CPU-only whisper.cpp reporting.
"""

import importlib
import json
import os
import subprocess
import sys
import threading
from types import ModuleType
from typing import Any, Callable, Dict, List, Optional, Tuple
from unittest.mock import MagicMock, patch

import pytest

from vocalinux.audio.capture import PortAudioCaptureSource, get_audio_input_devices
from vocalinux.audio.capture import test_audio_input as _run_test_audio_input
from vocalinux.audio.pipewire import (
    PIPEWIRE_INDEX_BASE,
    PIPEWIRE_INDEX_FLOOR,
    PipeWireSource,
    is_pipewire_device_index,
)
from vocalinux.audio.pulse_sources import (
    PULSE_INDEX_BASE,
    PULSE_SOURCE_ENV,
    PulseSource,
    _parse_pactl_json,
    _parse_pactl_text,
    _run_pactl,
    get_pulse_sources,
    is_pulse_device_index,
    pulse_label_for_name,
    pulse_source_env,
    resolve_pulse_source,
)
from vocalinux.utils import whispercpp_model_info
from vocalinux.utils.snap import SNAP_GPU_NOTE, running_in_snap

SNAP_ENV = {"SNAP": "/snap/vocalinux/42", "SNAP_NAME": "vocalinux"}

PACTL_JSON = [
    {
        "index": 52,
        "name": "alsa_input.pci-0000_00_1f.3.analog-stereo",
        "description": "Built-in Audio Analog Stereo",
        "monitor_of_sink": None,
        "properties": {"device.class": "sound"},
    },
    {
        "index": 51,
        "name": "alsa_output.pci-0000_00_1f.3.analog-stereo.monitor",
        "description": "Monitor of Built-in Audio Analog Stereo",
        "monitor_of_sink": "alsa_output.pci-0000_00_1f.3.analog-stereo",
        "properties": {"device.class": "monitor"},
    },
    {
        "index": 60,
        "name": "alsa_input.usb-Blue_Yeti-00.analog-stereo",
        "description": "Yeti Stereo Microphone",
        "monitor_of_sink": "n/a",
        "properties": {"device.class": "sound"},
    },
    {
        "index": 70,
        "name": "bluez_output.AA_BB.1.monitor",
        "description": "Headset monitor",
        "properties": {},
    },
]

PACTL_TEXT = """Source #51
\tState: SUSPENDED
\tName: alsa_output.pci-0000_00_1f.3.analog-stereo.monitor
\tDescription: Monitor of Built-in Audio Analog Stereo
\tDriver: PipeWire
\tMonitor of Sink: alsa_output.pci-0000_00_1f.3.analog-stereo
\tProperties:
\t\tdevice.class = "monitor"

Source #52
\tState: RUNNING
\tName: alsa_input.pci-0000_00_1f.3.analog-stereo
\tDescription: Built-in Audio Analog Stereo
\tDriver: PipeWire
\tMonitor of Sink: n/a
\tProperties:
\t\tdevice.description = "Built-in Audio Analog Stereo"
\t\tdevice.class = "sound"
"""


CommandResult = Tuple[int, str, str]


def _runner(
    responses: Dict[str, CommandResult], calls: Optional[List[List[str]]] = None
) -> Callable[[List[str]], CommandResult]:
    """Return a command runner answering by joined argv."""

    def run(args: List[str]) -> CommandResult:
        if calls is not None:
            calls.append(args)
        return responses[" ".join(args)]

    return run


def _have_pactl(name: str) -> Optional[str]:
    return "/snap/vocalinux/42/usr/bin/pactl" if name == "pactl" else None


class TestPactlParsing:
    def test_json_skips_monitors_by_sink_class_and_suffix(self) -> None:
        sources = _parse_pactl_json(json.dumps(PACTL_JSON))
        assert sources is not None
        assert [s.name for s in sources] == [
            "alsa_input.pci-0000_00_1f.3.analog-stereo",
            "alsa_input.usb-Blue_Yeti-00.analog-stereo",
        ]

    def test_json_rejects_non_json(self) -> None:
        assert _parse_pactl_json("Source #1\n") is None
        assert _parse_pactl_json('{"not": "a list"}') is None

    def test_text_skips_monitors(self) -> None:
        sources = _parse_pactl_text(PACTL_TEXT)
        assert sources == [
            PulseSource(
                name="alsa_input.pci-0000_00_1f.3.analog-stereo",
                description="Built-in Audio Analog Stereo",
                index=52,
            )
        ]


class TestPactlEdgeCases:
    def test_json_tolerates_malformed_entries(self) -> None:
        entries = [
            "not a dict",
            {"description": "no name"},
            {"index": "x", "name": "mic_a", "description": "Mic", "monitor_of_sink": ""},
            {"index": 3, "name": "mic_b", "monitor_of_sink": "speakers"},
        ]
        assert _parse_pactl_json(json.dumps({"not": "a list"})) is None
        sources = _parse_pactl_json(json.dumps(entries))
        assert sources == [PulseSource(name="mic_a", description="Mic", index=0)]

    def test_text_tolerates_preamble_nameless_and_bad_index_blocks(self) -> None:
        text = (
            "stray line before any source\n"
            "Source #x\n\tName: mic_a\n\tDescription: Mic\n\tMonitor of Sink: n/a\n"
            "Source #7\n\tDescription: no name\n"
        )
        assert _parse_pactl_text(text) == [PulseSource(name="mic_a", description="Mic", index=0)]

    def test_default_lookup_failure_still_lists_sources(self) -> None:
        def runner(args: List[str]) -> CommandResult:
            if args[-1] == "get-default-source":
                raise subprocess.TimeoutExpired(args, 3)
            return 0, json.dumps(PACTL_JSON), ""

        sources = get_pulse_sources(runner=runner, which=_have_pactl, environ=SNAP_ENV)
        assert len(sources) == 2
        assert not any(source.is_default for source in sources)

    def test_run_pactl_uses_the_c_locale_and_host_env(self) -> None:
        completed = subprocess.CompletedProcess(["pactl"], 0, stdout="ok", stderr=None)
        with patch("vocalinux.audio.pulse_sources.subprocess.run", return_value=completed) as run:
            assert _run_pactl(["pactl", "info"]) == (0, "ok", "")
        assert run.call_args.kwargs["env"]["LC_ALL"] == "C"


class TestGetPulseSources:
    def test_inert_outside_snap(self) -> None:
        runner = MagicMock()
        assert get_pulse_sources(runner=runner, which=_have_pactl, environ={}) == []
        runner.assert_not_called()

    def test_missing_pactl_returns_nothing(self) -> None:
        runner = MagicMock()
        assert get_pulse_sources(runner=runner, which=lambda _n: None, environ=SNAP_ENV) == []
        runner.assert_not_called()

    def test_lists_sources_in_server_order_and_flags_default(self) -> None:
        runner = _runner(
            {
                "pactl -f json list sources": (0, json.dumps(PACTL_JSON), ""),
                "pactl get-default-source": (0, "alsa_input.usb-Blue_Yeti-00.analog-stereo\n", ""),
            }
        )
        sources = get_pulse_sources(runner=runner, which=_have_pactl, environ=SNAP_ENV)
        assert [(s.display_name, s.is_default) for s in sources] == [
            ("Built-in Audio Analog Stereo", False),
            ("Yeti Stereo Microphone", True),
        ]

    def test_falls_back_to_text_when_json_is_unsupported(self) -> None:
        calls: List[List[str]] = []
        runner = _runner(
            {
                "pactl -f json list sources": (1, "", "pactl: invalid option -- 'f'"),
                "pactl list sources": (0, PACTL_TEXT, ""),
                "pactl get-default-source": (1, "", ""),
            },
            calls,
        )
        sources = get_pulse_sources(runner=runner, which=_have_pactl, environ=SNAP_ENV)
        assert [s.name for s in sources] == ["alsa_input.pci-0000_00_1f.3.analog-stereo"]
        assert ["pactl", "list", "sources"] in calls

    def test_shared_descriptions_are_disambiguated(self) -> None:
        duplicate = [
            {"index": 2, "name": "mic_b", "description": "USB Audio"},
            {"index": 1, "name": "mic_a", "description": "USB Audio"},
        ]
        runner = _runner(
            {
                "pactl -f json list sources": (0, json.dumps(duplicate), ""),
                "pactl get-default-source": (0, "mic_a", ""),
            }
        )
        sources = get_pulse_sources(runner=runner, which=_have_pactl, environ=SNAP_ENV)
        assert [s.display_name for s in sources] == ["USB Audio (mic_a)", "USB Audio (mic_b)"]

    def test_server_errors_return_nothing(self) -> None:
        def broken(_args: List[str]) -> CommandResult:
            raise OSError("connection refused")

        assert get_pulse_sources(runner=broken, which=_have_pactl, environ=SNAP_ENV) == []


class TestIndexRanges:
    def test_pulse_range_sits_below_pipewire(self) -> None:
        assert PULSE_INDEX_BASE < PIPEWIRE_INDEX_FLOOR <= PIPEWIRE_INDEX_BASE
        assert is_pulse_device_index(PULSE_INDEX_BASE)
        assert is_pulse_device_index(PULSE_INDEX_BASE - 3)
        assert not is_pipewire_device_index(PULSE_INDEX_BASE)
        assert is_pipewire_device_index(PIPEWIRE_INDEX_FLOOR)
        assert not is_pulse_device_index(PIPEWIRE_INDEX_FLOOR)

    @pytest.mark.parametrize("value", [None, True, -1, 0, 3, PIPEWIRE_INDEX_BASE])
    def test_other_indices_are_not_pulse(self, value: Optional[int]) -> None:
        assert not is_pulse_device_index(value)


class TestResolvePulseSource:
    sources = [
        PulseSource(name="mic_a", description="Built-in", index=1, label="Built-in"),
        PulseSource(name="mic_b", description="Yeti", index=2, label="Yeti"),
    ]

    def test_resolves_by_name_even_when_the_position_moved(self) -> None:
        assert resolve_pulse_source(PULSE_INDEX_BASE, "Yeti", self.sources) is self.sources[1]

    def test_resolves_by_position_without_a_name(self) -> None:
        resolved = resolve_pulse_source(PULSE_INDEX_BASE - 1, None, self.sources)
        assert resolved is self.sources[1]

    def test_gone_device_does_not_guess(self) -> None:
        assert resolve_pulse_source(PULSE_INDEX_BASE, "Unplugged", self.sources) is None
        assert resolve_pulse_source(PULSE_INDEX_BASE - 9, None, self.sources) is None

    def test_non_pulse_index_is_ignored(self) -> None:
        assert resolve_pulse_source(0, "Yeti", self.sources) is None

    def test_resolves_by_server_name_before_the_label(self) -> None:
        assert resolve_pulse_source(PULSE_INDEX_BASE, "mic_b", self.sources) is self.sources[1]


def _usb_listing(*names: str) -> List[PulseSource]:
    """List same-description microphones the way pactl reports them."""
    entries = [
        {"index": position, "name": name, "description": "USB Audio"}
        for position, name in enumerate(names, start=1)
    ]
    runner = _runner(
        {
            "pactl -f json list sources": (0, json.dumps(entries), ""),
            "pactl get-default-source": (0, names[0], ""),
        }
    )
    return get_pulse_sources(runner=runner, which=_have_pactl, environ=SNAP_ENV)


class TestSavedChoiceSurvivesLabelChanges:
    """Unplugging one of two same-named microphones relabels the other (#1018 review)."""

    def test_label_changes_when_the_twin_is_unplugged(self) -> None:
        before = _usb_listing("mic_a", "mic_b")
        after = _usb_listing("mic_a")
        assert before[0].display_name == "USB Audio (mic_a)"
        assert after[0].display_name == "USB Audio"

    def test_saved_server_name_still_resolves_after_unplug(self) -> None:
        before = _usb_listing("mic_a", "mic_b")
        assert before[0].display_name == "USB Audio (mic_a)"
        saved = before[0].name  # what Settings stores for that entry

        after = _usb_listing("mic_a")
        resolved = resolve_pulse_source(PULSE_INDEX_BASE, saved, after)
        assert resolved is not None and resolved.name == "mic_a"
        assert pulse_label_for_name(saved, after) == "USB Audio"

    def test_helpers_return_none_for_unknown_or_empty_input(self) -> None:
        sources = _usb_listing("mic_a")
        assert pulse_label_for_name(None, sources) is None
        assert pulse_label_for_name("mic_z", sources) is None

    def test_helpers_query_the_server_when_no_listing_is_given(self) -> None:
        sources = _usb_listing("mic_a")
        with patch("vocalinux.audio.pulse_sources.get_pulse_sources", return_value=sources):
            assert pulse_label_for_name("mic_a") == "USB Audio"


class TestPulseSourceEnv:
    def test_sets_and_removes(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(PULSE_SOURCE_ENV, None)
            with pulse_source_env("mic_b"):
                assert os.environ[PULSE_SOURCE_ENV] == "mic_b"
            assert PULSE_SOURCE_ENV not in os.environ

    def test_restores_previous_value(self) -> None:
        with patch.dict(os.environ, {PULSE_SOURCE_ENV: "user_choice"}):
            with pulse_source_env("mic_b"):
                assert os.environ[PULSE_SOURCE_ENV] == "mic_b"
            assert os.environ[PULSE_SOURCE_ENV] == "user_choice"

    def test_none_leaves_environment_alone(self) -> None:
        with patch.dict(os.environ, {PULSE_SOURCE_ENV: "user_choice"}):
            with pulse_source_env(None):
                assert os.environ[PULSE_SOURCE_ENV] == "user_choice"

    def test_snap_opens_are_serialized_across_threads(self) -> None:
        """A System Default open never sees another thread's PULSE_SOURCE (#1018 review)."""
        inside_first = threading.Event()
        release_first = threading.Event()
        seen: Dict[str, Optional[str]] = {}

        def choose_mic() -> None:
            with pulse_source_env("mic_b"):
                inside_first.set()
                release_first.wait(timeout=5)

        def open_default() -> None:
            with pulse_source_env(None):
                seen["default"] = os.environ.get(PULSE_SOURCE_ENV)

        with patch.dict(os.environ, SNAP_ENV):
            os.environ.pop(PULSE_SOURCE_ENV, None)
            first = threading.Thread(target=choose_mic)
            first.start()
            assert inside_first.wait(timeout=5)
            second = threading.Thread(target=open_default)
            second.start()
            second.join(timeout=0.2)
            assert second.is_alive(), "System Default open ran inside another open's scope"
            release_first.set()
            first.join(timeout=5)
            second.join(timeout=5)
            leaked = os.environ.get(PULSE_SOURCE_ENV)

        assert seen == {"default": None}
        assert leaked is None

    def test_overlapping_scopes_always_restore_the_environment(self) -> None:
        barrier = threading.Barrier(8)
        wrong: List[str] = []

        def open_with(name: str) -> None:
            barrier.wait(timeout=5)
            for _ in range(50):
                with pulse_source_env(name):
                    if os.environ.get(PULSE_SOURCE_ENV) != name:
                        wrong.append(name)

        with patch.dict(os.environ, SNAP_ENV):
            os.environ.pop(PULSE_SOURCE_ENV, None)
            threads = [threading.Thread(target=open_with, args=(f"mic_{n % 2}",)) for n in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
            leaked = os.environ.get(PULSE_SOURCE_ENV)

        assert wrong == []
        assert leaked is None


def _pyaudio_with_one_mic() -> Tuple[MagicMock, MagicMock]:
    mock_audio = MagicMock()
    mock_audio.get_device_count.return_value = 1
    mock_audio.get_default_input_device_info.return_value = {"index": 0, "name": "default"}
    mock_audio.get_device_info_by_index.return_value = {
        "index": 0,
        "name": "default",
        "maxInputChannels": 32,
    }
    return mock_audio, MagicMock(PyAudio=MagicMock(return_value=mock_audio))


class TestCaptureIntegration:
    sources = [
        PulseSource(
            name="mic_a", description="Built-in", index=1, is_default=True, label="Built-in"
        ),
        PulseSource(name="mic_b", description="Yeti", index=2, label="Yeti"),
    ]

    def test_device_list_appends_pulse_sources(self) -> None:
        _audio, mock_pyaudio = _pyaudio_with_one_mic()
        with (
            patch.dict(sys.modules, {"pyaudio": mock_pyaudio}),
            patch("vocalinux.audio.capture.get_system_audio_sources", return_value=[]),
            patch("vocalinux.audio.capture.get_pulse_sources", return_value=self.sources),
        ):
            devices = get_audio_input_devices()
        assert devices == [
            (PULSE_INDEX_BASE, "Built-in", True),
            (PULSE_INDEX_BASE - 1, "Yeti", False),
        ]

    def test_device_list_reuses_a_listing_it_is_given(self) -> None:
        _audio, mock_pyaudio = _pyaudio_with_one_mic()
        with (
            patch.dict(sys.modules, {"pyaudio": mock_pyaudio}),
            patch("vocalinux.audio.capture.get_system_audio_sources", return_value=[]),
            patch("vocalinux.audio.capture.get_pulse_sources") as listing,
        ):
            devices = get_audio_input_devices(pulse_sources=self.sources[1:])
        listing.assert_not_called()
        assert devices == [(PULSE_INDEX_BASE, "Yeti", False)]

    def _open_recording_env(
        self, device_index: int, device_name: str, sources: List[PulseSource]
    ) -> Tuple[Dict[str, object], Optional[str]]:
        mock_audio, mock_pyaudio = _pyaudio_with_one_mic()
        seen: Dict[str, object] = {}

        def fake_open(audio: Any, index: Optional[int]) -> Tuple[int, int, MagicMock]:
            seen["index"] = index
            seen["env"] = os.environ.get(PULSE_SOURCE_ENV)
            return 1, 16000, MagicMock()

        with (
            patch.dict(sys.modules, {"pyaudio": mock_pyaudio}),
            patch.dict(os.environ, {}, clear=False),
            patch("vocalinux.audio.pulse_sources.get_pulse_sources", return_value=sources),
            patch("vocalinux.audio.capture._open_capture_stream", side_effect=fake_open),
        ):
            os.environ.pop(PULSE_SOURCE_ENV, None)
            capture = PortAudioCaptureSource(device_index=device_index, device_name=device_name)
            capture.open(mock_audio)
            leaked = os.environ.get(PULSE_SOURCE_ENV)
        return seen, leaked

    def test_open_routes_the_default_device_to_the_chosen_source(self) -> None:
        seen, leaked = self._open_recording_env(PULSE_INDEX_BASE - 1, "Yeti", self.sources)
        assert seen == {"index": None, "env": "mic_b"}
        assert leaked is None

    def test_open_falls_back_to_default_when_the_source_is_gone(self) -> None:
        seen, leaked = self._open_recording_env(PULSE_INDEX_BASE, "Unplugged", self.sources)
        assert seen == {"index": None, "env": None}
        assert leaked is None

    def test_portaudio_selection_is_untouched(self) -> None:
        seen, _leaked = self._open_recording_env(0, "default", self.sources)
        assert seen["env"] is None

    def test_audio_test_uses_the_chosen_source(self) -> None:
        mock_audio, mock_pyaudio = _pyaudio_with_one_mic()
        stream = MagicMock()
        stream.get_read_available.return_value = 1024
        stream.read.return_value = b"\x00\x10" * 1024
        seen: Dict[str, object] = {}

        def fake_open(audio: Any, index: Optional[int]) -> Tuple[int, int, MagicMock]:
            seen["index"] = index
            seen["env"] = os.environ.get(PULSE_SOURCE_ENV)
            return 1, 16000, stream

        with (
            patch.dict(sys.modules, {"pyaudio": mock_pyaudio}),
            patch("vocalinux.audio.pulse_sources.get_pulse_sources", return_value=self.sources),
            patch("vocalinux.audio.capture._open_capture_stream", side_effect=fake_open),
        ):
            result = _run_test_audio_input(device_index=PULSE_INDEX_BASE - 1, duration=0.1)

        assert seen == {"index": None, "env": "mic_b"}
        assert result["success"] is True
        assert result["device_name"] == "Yeti"


class TestSnapGpuReporting:
    def setup_method(self) -> None:
        whispercpp_model_info.detect_compute_backend.cache_clear()

    def teardown_method(self) -> None:
        whispercpp_model_info.detect_compute_backend.cache_clear()

    def test_running_in_snap(self) -> None:
        assert running_in_snap(SNAP_ENV)
        assert running_in_snap({"SNAP": "/snap/vocalinux/42"})
        assert not running_in_snap({})

    def test_snap_reports_cpu_without_probing_host_gpu_tools(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level("INFO", logger="vocalinux.utils.whispercpp_model_info")
        with (
            patch.dict(os.environ, SNAP_ENV),
            patch.object(whispercpp_model_info, "detect_vulkan_support") as vulkan,
            patch.object(whispercpp_model_info, "detect_cuda_support") as cuda,
        ):
            backend, _info = whispercpp_model_info.detect_compute_backend()
        assert backend == whispercpp_model_info.ComputeBackend.CPU
        vulkan.assert_not_called()
        cuda.assert_not_called()
        assert SNAP_GPU_NOTE in caplog.text

    def test_note_points_at_builds_that_have_a_gpu_backend(self) -> None:
        assert "CPU" in SNAP_GPU_NOTE
        assert "AppImage" in SNAP_GPU_NOTE and "install.sh" in SNAP_GPU_NOTE

    def test_settings_subtitle_explains_the_snap(self) -> None:
        settings_dialog = _load_settings_dialog()
        with (
            patch.dict(os.environ, SNAP_ENV),
            patch(
                "vocalinux.speech_recognition.recognition_manager"
                ".detect_pywhispercpp_gpu_backend"
            ) as probe,
        ):
            subtitle = settings_dialog.SettingsDialog._gpu_acceleration_subtitle(MagicMock())
        assert subtitle == SNAP_GPU_NOTE
        probe.assert_not_called()


class TestSettingsPersistsServerName:
    """Settings saves the stable source name and finds it again after relabels."""

    def test_selection_after_unplug_matches_the_relabelled_source(self) -> None:
        settings_dialog = _load_settings_dialog()
        after = _usb_listing("mic_a")
        devices = [(0, "Webcam", False), (PULSE_INDEX_BASE, "USB Audio", True)]
        with patch("vocalinux.audio.pulse_sources.get_pulse_sources") as listing:
            matched = settings_dialog._resolve_audio_device_selection(
                devices, PULSE_INDEX_BASE - 1, "mic_a", after
            )
        assert matched == PULSE_INDEX_BASE
        listing.assert_not_called()

    def test_gone_source_is_not_matched_by_its_old_position(self) -> None:
        settings_dialog = _load_settings_dialog()
        devices = [(PULSE_INDEX_BASE, "USB Audio", True)]  # now mic_b
        matched = settings_dialog._resolve_audio_device_selection(
            devices, PULSE_INDEX_BASE, "mic_a", _usb_listing("mic_b")
        )
        assert matched is None

    def test_non_pulse_selection_keeps_label_matching(self) -> None:
        settings_dialog = _load_settings_dialog()
        devices = [(0, "Webcam", False), (1, "Yeti", False)]
        with patch.object(settings_dialog, "pulse_label_for_name") as lookup:
            matched = settings_dialog._resolve_audio_device_selection(devices, 3, "Yeti")
        assert matched == 1
        lookup.assert_not_called()

    def _choose(
        self,
        settings_dialog: ModuleType,
        device_id: str,
        label: str,
        names: Dict[int, str],
    ) -> MagicMock:
        dialog = MagicMock(_initializing=False, _audio_device_names={}, _pulse_source_names=names)
        dialog.audio_device_combo.get_active_id.return_value = device_id
        dialog.audio_device_combo.get_active_text.return_value = label
        # Choosing a microphone runs on the GTK thread: it must not query the server.
        with (
            patch.object(settings_dialog, "get_pulse_sources") as listing,
            patch("vocalinux.audio.pulse_sources.get_pulse_sources") as module_listing,
        ):
            settings_dialog.SettingsDialog._on_audio_device_changed(dialog, None)
        listing.assert_not_called()
        module_listing.assert_not_called()
        return dialog

    def test_choosing_a_snap_source_saves_its_server_name(self) -> None:
        settings_dialog = _load_settings_dialog()
        names = {PULSE_INDEX_BASE: "mic_a", PULSE_INDEX_BASE - 1: "mic_b"}
        dialog = self._choose(
            settings_dialog, str(PULSE_INDEX_BASE), "USB Audio (mic_a) (default)", names
        )
        dialog.config_manager.set.assert_any_call("audio", "device_name", "mic_a")
        dialog.speech_engine.set_audio_device.assert_called_once_with(PULSE_INDEX_BASE, "mic_a")

    def test_choosing_a_portaudio_device_saves_its_label(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = self._choose(settings_dialog, "1", "Yeti", {})
        dialog.config_manager.set.assert_any_call("audio", "device_name", "Yeti")

    def test_device_list_keeps_each_entry_server_name(self) -> None:
        """Populating lists the server once and maps dropdown entries to names."""
        settings_dialog = _load_settings_dialog()
        sources = _usb_listing("mic_a", "mic_b")
        dialog = MagicMock()
        dialog.config_manager.get_optional_int.return_value = PULSE_INDEX_BASE - 1
        dialog.config_manager.get.return_value = "mic_b"
        devices = [
            (PULSE_INDEX_BASE, sources[0].display_name, True),
            (PULSE_INDEX_BASE - 1, sources[1].display_name, False),
        ]
        with (
            patch.object(settings_dialog, "get_pulse_sources", return_value=sources) as listing,
            patch(
                "vocalinux.speech_recognition.recognition_manager.get_audio_input_devices",
                return_value=devices,
            ) as get_devices,
            patch("vocalinux.audio.pulse_sources.get_pulse_sources") as relisting,
        ):
            settings_dialog.SettingsDialog._populate_audio_devices(dialog)
        listing.assert_called_once_with()
        get_devices.assert_called_once_with(pulse_sources=sources)
        relisting.assert_not_called()
        assert dialog._pulse_source_names == {
            PULSE_INDEX_BASE: "mic_a",
            PULSE_INDEX_BASE - 1: "mic_b",
        }
        dialog.audio_device_combo.set_active_id.assert_called_with(str(PULSE_INDEX_BASE - 1))


class TestAudioDeviceTooltip:
    """The fixed-width dropdown truncates long names; the tooltip shows them whole (#1029)."""

    _SOF = "sof-hda-dsp: - (hw:0,6)"

    def _combo(self, device_id: Optional[str], label: Optional[str]) -> MagicMock:
        combo = MagicMock()
        combo.get_active_id.return_value = device_id
        combo.get_active_text.return_value = label
        return combo

    def test_choosing_a_device_shows_its_full_name_in_the_tooltip(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = MagicMock(_initializing=False, _audio_device_names={}, _pulse_source_names={})
        dialog.audio_device_combo = self._combo("1", self._SOF)
        settings_dialog.SettingsDialog._on_audio_device_changed(dialog, None)
        dialog.audio_device_combo.set_tooltip_text.assert_called_with(self._SOF)

    def test_system_default_keeps_the_generic_tooltip(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = MagicMock(_initializing=False, _audio_device_names={}, _pulse_source_names={})
        dialog.audio_device_combo = self._combo("-1", "System Default")
        settings_dialog.SettingsDialog._on_audio_device_changed(dialog, None)
        dialog.audio_device_combo.set_tooltip_text.assert_called_with(
            "Select the microphone to use for voice recognition"
        )

    def test_populating_shows_the_saved_device_in_the_tooltip(self) -> None:
        """The saved device is selected before the change handler is wired up."""
        settings_dialog = _load_settings_dialog()
        dialog = MagicMock()
        dialog.config_manager.get_optional_int.return_value = 1
        dialog.config_manager.get.return_value = self._SOF
        dialog.audio_device_combo = self._combo("1", self._SOF)
        devices = [(0, "sof-hda-dsp: - (hw:0,0)", False), (1, self._SOF, False)]
        with (
            patch.object(settings_dialog, "get_pulse_sources", return_value=[]),
            patch(
                "vocalinux.speech_recognition.recognition_manager.get_audio_input_devices",
                return_value=devices,
            ),
        ):
            settings_dialog.SettingsDialog._populate_audio_devices(dialog)
        dialog.audio_device_combo.set_tooltip_text.assert_called_with(self._SOF)

    def test_non_integer_device_id_keeps_label_tooltip_without_crashing(self) -> None:
        settings_dialog = _load_settings_dialog()
        combo = self._combo("not-an-int", self._SOF)
        settings_dialog._sync_audio_device_tooltip(combo, {1: self._SOF})
        combo.set_tooltip_text.assert_called_with(self._SOF)


class TestFriendlyAlsaLabels:
    """Settings shows PipeWire's description but saves PortAudio's name (#1029)."""

    _SOF = "sof-hda-dsp: - (hw:0,6)"
    _FRIENDLY = "Digital Microphone (hw:0,6)"

    def test_list_shows_description_and_remembers_portaudio_name(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = MagicMock()
        dialog.config_manager.get_optional_int.return_value = None
        devices = [(1, self._SOF, True), (2, "Blue Yeti", False)]
        with (
            patch.object(settings_dialog, "get_pulse_sources", return_value=[]),
            patch.object(
                settings_dialog,
                "get_alsa_capture_descriptions",
                return_value={"hw:0,6": "Digital Microphone"},
            ),
            patch(
                "vocalinux.speech_recognition.recognition_manager.get_audio_input_devices",
                return_value=devices,
            ),
        ):
            settings_dialog.SettingsDialog._populate_audio_devices(dialog)
        dialog.audio_device_combo.append.assert_any_call("1", f"{self._FRIENDLY} (default)")
        dialog.audio_device_combo.append.assert_any_call("2", "Blue Yeti")
        assert dialog._audio_device_names == {1: self._SOF, 2: "Blue Yeti"}

    def test_non_portaudio_devices_are_never_relabelled(self) -> None:
        """PipeWire system-audio monitors and snap PulseAudio entries keep their labels."""
        settings_dialog = _load_settings_dialog()
        dialog = MagicMock()
        dialog.config_manager.get_optional_int.return_value = None
        system_sink = "System audio: Pro Audio (hw:0,6)"
        devices = [(1, self._SOF, False), (-2, system_sink, True)]
        with (
            patch.object(settings_dialog, "get_pulse_sources", return_value=[]),
            patch.object(
                settings_dialog,
                "get_alsa_capture_descriptions",
                return_value={"hw:0,6": "Digital Microphone"},
            ),
            patch(
                "vocalinux.speech_recognition.recognition_manager.get_audio_input_devices",
                return_value=devices,
            ),
        ):
            settings_dialog.SettingsDialog._populate_audio_devices(dialog)
        dialog.audio_device_combo.append.assert_any_call("1", self._FRIENDLY)
        dialog.audio_device_combo.append.assert_any_call("-2", f"{system_sink} (default)")
        assert dialog._audio_device_names == {1: self._SOF, -2: system_sink}

    def test_skips_pipewire_lookup_when_no_portaudio_hw_devices_present(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = MagicMock()
        dialog.config_manager.get_optional_int.return_value = None
        devices = [(0, "Blue Yeti", True), (-2, "System audio: Speakers (hw:0,0)", False)]
        with (
            patch.object(settings_dialog, "get_pulse_sources", return_value=[]),
            patch.object(
                settings_dialog,
                "get_alsa_capture_descriptions",
                return_value={"hw:0,0": "Headset Microphone"},
            ) as lookup,
            patch(
                "vocalinux.speech_recognition.recognition_manager.get_audio_input_devices",
                return_value=devices,
            ),
        ):
            settings_dialog.SettingsDialog._populate_audio_devices(dialog)
        lookup.assert_not_called()

    def test_saved_relabelled_device_restores_selection_and_dual_line_tooltip(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = MagicMock()
        dialog.config_manager.get_optional_int.return_value = 99  # stale index
        dialog.config_manager.get.return_value = self._SOF
        dialog.audio_device_combo.get_active_id.return_value = "1"
        dialog.audio_device_combo.get_active_text.return_value = self._FRIENDLY
        devices = [(1, self._SOF, False)]
        with (
            patch.object(settings_dialog, "get_pulse_sources", return_value=[]),
            patch.object(
                settings_dialog,
                "get_alsa_capture_descriptions",
                return_value={"hw:0,6": "Digital Microphone"},
            ),
            patch(
                "vocalinux.speech_recognition.recognition_manager.get_audio_input_devices",
                return_value=devices,
            ),
        ):
            settings_dialog.SettingsDialog._populate_audio_devices(dialog)
        dialog.audio_device_combo.set_active_id.assert_called_with("1")
        dialog.audio_device_combo.set_tooltip_text.assert_called_with(
            f"{self._FRIENDLY}\n{self._SOF}"
        )

    def test_choosing_a_relabelled_device_saves_its_portaudio_name(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = MagicMock(
            _initializing=False, _audio_device_names={1: self._SOF}, _pulse_source_names={}
        )
        dialog.audio_device_combo.get_active_id.return_value = "1"
        dialog.audio_device_combo.get_active_text.return_value = f"{self._FRIENDLY} (default)"
        settings_dialog.SettingsDialog._on_audio_device_changed(dialog, None)
        dialog.config_manager.set.assert_any_call("audio", "device_name", self._SOF)
        dialog.speech_engine.set_audio_device.assert_called_once_with(1, self._SOF)
        dialog.audio_device_combo.set_tooltip_text.assert_called_with(
            f"{self._FRIENDLY} (default)\n{self._SOF}"
        )


class TestAudioStatusMarkup:
    """Device names and errors are free text; the status label parses Pango markup."""

    def _glib(self) -> MagicMock:
        from xml.sax.saxutils import escape

        return MagicMock(markup_escape_text=MagicMock(side_effect=escape))

    def test_selected_device_name_is_escaped(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = MagicMock(_initializing=False, _audio_device_names={}, _pulse_source_names={})
        dialog.audio_device_combo.get_active_id.return_value = "2"
        dialog.audio_device_combo.get_active_text.return_value = "Mic & Line <A2DP>"
        with patch.object(settings_dialog, "GLib", self._glib()):
            settings_dialog.SettingsDialog._on_audio_device_changed(dialog, None)
        dialog.audio_test_status.set_markup.assert_called_with(
            "<i>Selected: Mic &amp; Line &lt;A2DP&gt;</i>"
        )

    def test_test_failure_message_is_escaped(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = MagicMock()
        with patch.object(settings_dialog, "GLib", self._glib()):
            settings_dialog.SettingsDialog._handle_audio_test_result(
                dialog, {"success": False, "error": "Invalid device <hw:0,6> & busy"}
            )
        dialog.audio_test_status.set_markup.assert_called_with(
            "<span foreground='#c01c28'>✗ Test failed:</span> "
            "Invalid device &lt;hw:0,6&gt; &amp; busy"
        )


class TestUnavailableSavedSystemAudio:
    """A saved system-audio source that is gone is kept, never swapped for the mic."""

    _SAVED = "System audio: USB DAC (alsa_output.usb_dac)"

    def _populate(
        self,
        settings_dialog: ModuleType,
        index: int,
        name: str,
        devices: Optional[List[Tuple[int, str, bool]]] = None,
        resolved: Optional[PipeWireSource] = None,
    ) -> MagicMock:
        dialog = MagicMock()
        dialog.config_manager.get_optional_int.return_value = index
        dialog.config_manager.get.return_value = name
        if devices is None:
            devices = [
                (0, "Blue Yeti", True),
                (-2, "System audio: Speakers (alsa_output.pci)", False),
            ]
        with (
            patch.object(settings_dialog, "resolve_pipewire_source", return_value=resolved),
            patch.object(settings_dialog, "get_pulse_sources", return_value=[]),
            patch(
                "vocalinux.speech_recognition.recognition_manager.get_audio_input_devices",
                return_value=devices,
            ),
        ):
            settings_dialog.SettingsDialog._populate_audio_devices(dialog)
        return dialog

    def test_unavailable_monitor_is_kept_and_shown(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = self._populate(settings_dialog, -3, self._SAVED)
        dialog.audio_device_combo.append.assert_any_call(
            "unavailable", f"Unavailable \u2014 {self._SAVED}"
        )
        dialog.audio_device_row.set_subtitle.assert_called_with(
            settings_dialog._AUDIO_DEVICE_UNAVAILABLE_SUBTITLE
        )
        dialog.audio_device_combo.set_active_id.assert_called_with("unavailable")
        dialog.config_manager.set.assert_not_called()
        dialog.config_manager.save_settings.assert_not_called()
        dialog.speech_engine.set_audio_device.assert_not_called()

    def test_index_taken_by_another_sink_is_not_matched(self) -> None:
        # Two sinks: the saved one (-3) vanished and the ALSA sink now sits at -3.
        # Matching by index alone would silently select and later save the ALSA sink.
        settings_dialog = _load_settings_dialog()
        devices = [
            (0, "Blue Yeti", True),
            (-2, "System audio: Speakers (alsa_output.pci)", False),
            (-3, "System audio: Built-in Audio Analog Stereo", False),
        ]
        dialog = self._populate(settings_dialog, -3, self._SAVED, devices)
        dialog.audio_device_combo.set_active_id.assert_called_with("unavailable")
        dialog.config_manager.set.assert_not_called()
        dialog.speech_engine.set_audio_device.assert_not_called()

    def _resolve_with_live_sinks(self, saved_name: str, sinks: List[PipeWireSource]) -> Any:
        """Run the real PipeWire resolver against ``sinks`` (no pw-dump)."""
        settings_dialog = _load_settings_dialog()
        devices = [(0, "Blue Yeti", True)] + [
            (PIPEWIRE_INDEX_BASE - i, sink.display_name, False) for i, sink in enumerate(sinks)
        ]
        with patch("vocalinux.audio.pipewire.get_system_audio_sources", return_value=sinks):
            return settings_dialog._resolve_audio_device_selection(devices, -3, saved_name)

    def test_renamed_sink_saved_with_node_name_suffix_is_found(self) -> None:
        # The "(node.name)" suffix is only written when two sinks shared a description.
        renamed = PipeWireSource("alsa_output.usb_dac", "New DAC", 7, label="New DAC")
        assert self._resolve_with_live_sinks(self._SAVED, [renamed]) == PIPEWIRE_INDEX_BASE

    def test_renamed_sink_saved_by_description_needs_reselecting(self) -> None:
        # Config keeps only the display name; after a description change nothing
        # identifies the sink, so Settings and capture both report it unavailable.
        renamed = PipeWireSource("vtsnk", "VTestRenamed", 7, label="VTestRenamed")
        alsa = PipeWireSource("alsa_output.pci", "Built-in Audio", 3, label="Built-in Audio")
        assert self._resolve_with_live_sinks("System audio: VTestSink", [alsa, renamed]) is None

    def test_renamed_sink_is_matched_by_its_own_name_not_the_first_sink(self) -> None:
        renamed = PipeWireSource("alsa_output.usb_dac", "New DAC", 7, label="New DAC")
        alsa = PipeWireSource("alsa_output.pci", "Built-in Audio", 3, label="Built-in Audio")
        assert self._resolve_with_live_sinks(self._SAVED, [alsa, renamed]) == (
            PIPEWIRE_INDEX_BASE - 1
        )

    def test_legacy_default_suffix_still_resolves_a_shared_description(self) -> None:
        # Two sinks share "USB DAC"; the saved position (-3) picks the second one.
        # The resolver must see the name without the UI " (default)" suffix.
        first = PipeWireSource("dac_a", "USB DAC", 3, label="USB DAC (dac_a)")
        second = PipeWireSource("dac_b", "USB DAC", 7, label="USB DAC (dac_b)")
        saved = "System audio: USB DAC (default)"
        assert self._resolve_with_live_sinks(saved, [first, second]) == PIPEWIRE_INDEX_BASE - 1

    def test_resolved_sink_never_matches_a_non_pipewire_entry_with_its_name(self) -> None:
        settings_dialog = _load_settings_dialog()
        source = PipeWireSource("alsa_output.usb_dac", "New DAC", 7, label="New DAC")
        devices = [(4, source.display_name, False), (-2, source.display_name, False)]
        with patch.object(settings_dialog, "resolve_pipewire_source", return_value=source):
            assert settings_dialog._resolve_audio_device_selection(devices, -3, self._SAVED) == -2

    def test_system_audio_name_outside_the_pipewire_range_is_not_matched_by_index(
        self,
    ) -> None:
        # The name alone marks it as system audio; index 5 is now a microphone.
        settings_dialog = _load_settings_dialog()
        devices = [(5, "Blue Yeti", True)]
        with patch.object(settings_dialog, "resolve_pipewire_source", return_value=None):
            assert settings_dialog._resolve_audio_device_selection(devices, 5, self._SAVED) is None

    def test_portaudio_device_with_the_same_label_is_not_matched(self) -> None:
        # A PortAudio input can carry the identical label; only a monitor may match it.
        settings_dialog = _load_settings_dialog()
        devices = [(0, "Blue Yeti", True), (5, self._SAVED, False)]
        with patch.object(settings_dialog, "resolve_pipewire_source", return_value=None):
            assert settings_dialog._resolve_audio_device_selection(devices, -3, self._SAVED) is None

    def test_unnamed_legacy_monitor_matches_the_listed_index_without_a_second_read(
        self,
    ) -> None:
        # No stored name: the listed index is the only identity. Re-reading PipeWire
        # (here: the sink vanished after the list was built) must not override it.
        settings_dialog = _load_settings_dialog()
        devices = [(0, "Blue Yeti", True), (-3, "System audio: USB DAC", False)]
        with patch("vocalinux.audio.pipewire.get_system_audio_sources", return_value=[]) as read:
            assert settings_dialog._resolve_audio_device_selection(devices, -3, None) == -3
        read.assert_not_called()

    def test_unnamed_legacy_monitor_is_kept_with_a_generic_label(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = self._populate(settings_dialog, -3, None)
        dialog.audio_device_combo.append.assert_any_call(
            "unavailable", "Unavailable \u2014 System audio"
        )
        dialog.audio_device_combo.set_active_id.assert_called_with("unavailable")
        dialog.config_manager.set.assert_not_called()

    def test_system_audio_name_with_non_pipewire_index_is_kept(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = self._populate(settings_dialog, 5, self._SAVED)
        dialog.audio_device_combo.set_active_id.assert_called_with("unavailable")
        dialog.config_manager.set.assert_not_called()
        dialog.speech_engine.set_audio_device.assert_not_called()

    def test_available_source_resets_the_row_subtitle(self) -> None:
        # After Refresh finds the source again, the warning subtitle must go away.
        settings_dialog = _load_settings_dialog()
        dialog = self._populate(settings_dialog, -2, "System audio: Speakers (alsa_output.pci)")
        dialog.audio_device_combo.set_active_id.assert_called_with("-2")
        dialog.audio_device_row.set_subtitle.assert_called_once_with(
            settings_dialog._AUDIO_DEVICE_SUBTITLE
        )

    def test_choosing_another_source_restores_the_row_subtitle(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = MagicMock(_initializing=False, _audio_device_names={}, _pulse_source_names={})
        dialog.audio_device_combo.get_active_id.return_value = "0"
        dialog.audio_device_combo.get_active_text.return_value = "Blue Yeti"
        settings_dialog.SettingsDialog._on_audio_device_changed(dialog, None)
        dialog.audio_device_row.set_subtitle.assert_called_with(
            settings_dialog._AUDIO_DEVICE_SUBTITLE
        )

    def test_unavailable_microphone_still_falls_back_to_default(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = self._populate(settings_dialog, 5, "Gone Mic")
        dialog.audio_device_combo.set_active_id.assert_called_with("-1")
        dialog.config_manager.set.assert_any_call("audio", "device_index", None)
        dialog.speech_engine.set_audio_device.assert_called_once_with(None, None)

    def test_selecting_the_placeholder_saves_nothing(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = MagicMock(_initializing=False, _audio_device_names={}, _pulse_source_names={})
        dialog.audio_device_combo.get_active_id.return_value = "unavailable"
        settings_dialog.SettingsDialog._on_audio_device_changed(dialog, None)
        dialog.config_manager.set.assert_not_called()
        dialog.speech_engine.set_audio_device.assert_not_called()

    def test_test_button_does_not_record_another_source(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = MagicMock()
        dialog.audio_device_combo.get_active_id.return_value = "unavailable"
        with patch.object(settings_dialog.threading, "Thread") as thread:
            settings_dialog.SettingsDialog._on_test_audio_clicked(dialog, None)
        thread.assert_not_called()
        dialog.audio_test_status.set_markup.assert_called_with(
            "<i>Saved system audio source is unavailable</i>"
        )

    def test_refresh_reports_it_is_still_unavailable(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog = MagicMock()
        dialog.audio_device_combo.get_active_id.return_value = "unavailable"
        settings_dialog.SettingsDialog._on_refresh_audio_devices(dialog, None)
        dialog._populate_audio_devices.assert_called_once_with()
        dialog.audio_test_status.set_markup.assert_called_with(
            "<i>Saved system audio source is unavailable</i>"
        )


class _StatefulCombo:
    """Just enough Gtk.ComboBoxText to replay a selection sequence, emitting "changed"."""

    def __init__(self) -> None:
        self.rows: List[Tuple[str, str]] = []
        self.active: Optional[int] = None
        self.on_changed: Callable[[], None] = lambda: None

    def remove_all(self) -> None:
        self.rows, self.active = [], None

    def append(self, row_id: str, label: str) -> None:
        self.rows.append((row_id, label))

    def remove(self, position: int) -> None:
        active_id = self.get_active_id()
        del self.rows[position]
        self.active = next((i for i, row in enumerate(self.rows) if row[0] == active_id), None)

    def set_active_id(self, row_id: str) -> bool:
        for i, (rid, _label) in enumerate(self.rows):
            if rid == row_id:
                self.active = i
                self.on_changed()
                return True
        return False

    def get_active_id(self) -> Optional[str]:
        return None if self.active is None else self.rows[self.active][0]

    def get_active_text(self) -> Optional[str]:
        return None if self.active is None else self.rows[self.active][1]

    def set_tooltip_text(self, _text: str) -> None:
        pass


class TestUnavailablePlaceholderAfterChoosingAnotherSource:
    """Unavailable monitor -> user picks the mic: the old entry must not come back."""

    _MIC_AND_SPEAKERS = [(0, "Blue Yeti", True), (-2, "System audio: Speakers", False)]

    def _wired_dialog(self, settings_dialog: ModuleType) -> Tuple[MagicMock, _StatefulCombo]:
        """A dialog past initialization whose combo emits "changed" into the real handler."""
        config: Dict[str, Any] = {"device_index": -3, "device_name": "System audio: USB DAC"}
        dialog = MagicMock(_initializing=False, _pulse_source_names={}, config=config)
        dialog.config_manager.get_optional_int.side_effect = lambda _s, k, d=None: config.get(k)
        dialog.config_manager.get.side_effect = lambda _s, k, d=None: config.get(k)
        dialog.config_manager.set.side_effect = lambda _s, k, v: config.__setitem__(k, v)
        combo = dialog.audio_device_combo = _StatefulCombo()
        combo.on_changed = lambda: settings_dialog.SettingsDialog._on_audio_device_changed(
            dialog, None
        )
        return dialog, combo

    def _populate(
        self, settings_dialog: ModuleType, dialog: MagicMock, devices: List[Tuple[int, str, bool]]
    ) -> None:
        with (
            patch.object(settings_dialog, "resolve_pipewire_source", return_value=None),
            patch.object(settings_dialog, "get_pulse_sources", return_value=[]),
            patch(
                "vocalinux.speech_recognition.recognition_manager.get_audio_input_devices",
                return_value=devices,
            ),
        ):
            settings_dialog.SettingsDialog._populate_audio_devices(dialog)

    def test_refresh_keeps_the_placeholder_selected(self) -> None:
        # Refresh repopulates after initialization, so selecting the placeholder
        # reaches the change handler; it must not remove the entry it just chose.
        settings_dialog = _load_settings_dialog()
        dialog, combo = self._wired_dialog(settings_dialog)
        self._populate(settings_dialog, dialog, self._MIC_AND_SPEAKERS)
        assert combo.get_active_id() == "unavailable"
        assert dialog.config["device_name"] == "System audio: USB DAC"

    def test_a_second_choice_removes_no_real_device(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog, combo = self._wired_dialog(settings_dialog)
        self._populate(settings_dialog, dialog, self._MIC_AND_SPEAKERS)
        combo.set_active_id("0")
        combo.set_active_id("-2")
        assert [row_id for row_id, _label in combo.rows] == ["-1", "0", "-2"]
        assert dialog.config["device_index"] == -2

    def test_refresh_after_the_source_returns_forgets_the_old_placeholder(self) -> None:
        settings_dialog = _load_settings_dialog()
        dialog, combo = self._wired_dialog(settings_dialog)
        self._populate(settings_dialog, dialog, self._MIC_AND_SPEAKERS)
        back = self._MIC_AND_SPEAKERS + [(-3, "System audio: USB DAC", False)]
        self._populate(settings_dialog, dialog, back)
        assert combo.get_active_id() == "-3"
        combo.set_active_id("0")
        assert [row_id for row_id, _label in combo.rows] == ["-1", "0", "-2", "-3"]

    def test_placeholder_cannot_reselect_a_source_config_does_not_use(self) -> None:
        settings_dialog = _load_settings_dialog()
        config = {"device_index": -3, "device_name": "System audio: USB DAC"}
        engine: Dict[str, Any] = {}
        dialog = MagicMock(_initializing=True, _pulse_source_names={})
        dialog.config_manager.get_optional_int.side_effect = lambda _s, k, d=None: config.get(k)
        dialog.config_manager.get.side_effect = lambda _s, k, d=None: config.get(k)
        dialog.config_manager.set.side_effect = lambda _s, k, v: config.__setitem__(k, v)
        dialog.speech_engine.set_audio_device.side_effect = lambda i, n: engine.update(
            index=i, name=n
        )
        combo = dialog.audio_device_combo = _StatefulCombo()
        combo.on_changed = lambda: settings_dialog.SettingsDialog._on_audio_device_changed(
            dialog, None
        )
        devices = [(0, "Blue Yeti", True), (-2, "System audio: Speakers", False)]
        with (
            patch.object(settings_dialog, "resolve_pipewire_source", return_value=None),
            patch.object(settings_dialog, "get_pulse_sources", return_value=[]),
            patch(
                "vocalinux.speech_recognition.recognition_manager.get_audio_input_devices",
                return_value=devices,
            ),
        ):
            settings_dialog.SettingsDialog._populate_audio_devices(dialog)
        assert combo.get_active_id() == "unavailable"
        assert config["device_name"] == "System audio: USB DAC"

        dialog._initializing = False
        dialog._audio_device_names = {0: "Blue Yeti"}
        combo.set_active_id("0")
        assert config == {"device_index": 0, "device_name": "Blue Yeti"}
        assert engine == {"index": 0, "name": "Blue Yeti"}

        assert combo.set_active_id("unavailable") is False
        assert combo.get_active_id() == "0"
        assert "unavailable" not in [row_id for row_id, _label in combo.rows]


def _load_settings_dialog() -> ModuleType:
    """Import settings_dialog with real GTK base classes so its methods are callable.

    Mirrors the helper in test_download_error_reporting.py and restores the
    module afterwards.
    """
    import vocalinux.ui as ui_pkg

    repository = sys.modules["gi.repository"]
    bases = {name: type(name, (), {}) for name in ("Box", "ListBoxRow", "Dialog")}
    saved = sys.modules.pop("vocalinux.ui.settings_dialog", None)
    try:
        with patch.object(repository, "Gtk", MagicMock(**bases)):
            module = importlib.import_module("vocalinux.ui.settings_dialog")
    finally:
        sys.modules.pop("vocalinux.ui.settings_dialog", None)
        if saved is not None:
            sys.modules["vocalinux.ui.settings_dialog"] = saved
            ui_pkg.settings_dialog = saved
        else:
            ui_pkg.__dict__.pop("settings_dialog", None)
    return module
