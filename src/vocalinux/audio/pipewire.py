"""PipeWire capture: monitor/system-audio sources through ``pw-record``.

PortAudio enumerates ALSA and PulseAudio devices, not PipeWire nodes, so a
sink's monitor (everything playing through it) is unreachable through the
microphone path. ``pw-record`` is the native PipeWire recorder: pointed at an
``Audio/Sink`` node with ``stream.capture.sink=true`` it captures that sink's
monitor (without the property the session manager skips a sink target and
links the default microphone instead). ``node.dont-fallback`` and
``node.dont-reconnect`` make a vanished sink end the recording instead of
silently moving it to another sink. PipeWire converts to
the requested format in the graph, so no PortAudio-style format negotiation is
needed. With ``-`` it streams raw s16 PCM on stdout (PipeWire 1.3.81+ needs
``--raw`` for that, older releases reject the option), which this module
wraps in the same ``read``/``stop_stream``/``close`` shape the capture
loop uses for PortAudio streams.

Sources are enumerated with ``pw-dump`` (one JSON document describing every
object in the daemon). Each ``Audio/Sink`` — physical or virtual — becomes a
selectable "System audio" device. Per-application stream capture is a
different problem and deliberately out of scope here.
"""

from __future__ import annotations

import json
import logging
import os
import re
import select
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Set, Tuple

from ..utils.host_process import host_env
from .errors import CaptureStalledError

logger = logging.getLogger(__name__)

#: Display-name prefix marking a PipeWire system-audio entry. Kept free of
#: the substrings ``_is_virtual_device`` filters on ("pipewire", "monitor"),
#: which only apply to PortAudio pseudo-devices.
SYSTEM_AUDIO_PREFIX = "System audio: "

#: Device index assigned to the first PipeWire source. PortAudio indices are
#: non-negative and -1 already means "system default", so PipeWire sources
#: count down from -2.
PIPEWIRE_INDEX_BASE = -2

#: Lowest index a PipeWire source can take. Indices below it belong to the
#: snap's PulseAudio sources (see ``pulse_sources.PULSE_INDEX_BASE``).
PIPEWIRE_INDEX_FLOOR = -999

#: pw-dump media classes whose monitor a user can meaningfully record.
_MONITOR_CLASSES = frozenset({"Audio/Sink", "Audio/Sink/Virtual"})

#: pw-dump media classes of capture nodes a PortAudio ALSA device can map to.
_CAPTURE_CLASSES = frozenset({"Audio/Source", "Audio/Duplex"})

#: ALSA hardware device prefix in a PipeWire ``api.alsa.path`` (``hw:0,6``,
#: ``plughw:0,6``, ``_ucm0001.hw:sofhdadsp,6``).
_ALSA_HW_PATH_PREFIX = re.compile(r"^(?:_ucm[0-9a-fA-F]+\.)?(?:plug)?hw:(.+)$")

#: Trailing ALSA hardware address PortAudio appends to its device names, as
#: in ``sof-hda-dsp: - (hw:0,6)``.
_PORTAUDIO_HW_SUFFIX = re.compile(r"\(hw:([0-9]+),([0-9]+)\)\s*$")

#: Metadata keys carrying the effective and configured default sink.
_DEFAULT_SINK_KEYS = ("default.audio.sink", "default.configured.audio.sink")

_COMMAND_TIMEOUT_SECONDS = 3.0

CommandResult = Tuple[int, str, str]
CommandRunner = Callable[[List[str]], CommandResult]
Which = Callable[[str], Optional[str]]
Popen = Callable[..., "subprocess.Popen[bytes]"]


@dataclass(frozen=True)
class PipeWireSource:
    """An ``Audio/Sink`` node whose monitor can be recorded.

    Attributes:
        node_name: ``node.name`` — the stable identifier ``pw-record
            --target`` accepts (e.g. ``alsa_output.pci-0000_00_1f.3.analog-stereo``).
        description: Human-readable ``node.description``.
        serial: ``object.serial``, used for deterministic ordering.
        is_default: True when the daemon's default sink metadata names this node.
        label: Display label with collisions already disambiguated.
    """

    node_name: str
    description: str
    serial: int
    is_default: bool = False
    label: str = ""

    @property
    def display_name(self) -> str:
        """Device-list name: prefix plus the (disambiguated) label."""
        return f"{SYSTEM_AUDIO_PREFIX}{self.label or self.description or self.node_name}"


def _run_host_command(args: List[str]) -> CommandResult:
    """Run a host PipeWire tool. The caller handles a non-zero status."""
    completed = subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_COMMAND_TIMEOUT_SECONDS,
        check=False,
        env=host_env(),
    )
    return completed.returncode, completed.stdout or "", completed.stderr or ""


def _parse_pw_dump(objects: object) -> List[PipeWireSource]:
    """Extract monitor-able sink nodes and default-sink names from ``pw-dump``."""
    if not isinstance(objects, list):
        return []
    sinks: List[PipeWireSource] = []
    default_names = set()
    for obj in objects:
        if not isinstance(obj, dict):
            continue
        info = obj.get("info") or {}
        if not isinstance(info, dict):
            continue
        if obj.get("type") == "PipeWire:Interface:Node":
            props = info.get("props") or {}
            if not isinstance(props, dict):
                continue
            if props.get("media.class") not in _MONITOR_CLASSES:
                continue
            node_name = props.get("node.name")
            if not node_name:
                continue
            try:
                serial = int(props.get("object.serial") or obj.get("id") or 0)
            except (TypeError, ValueError):
                serial = 0
            sinks.append(
                PipeWireSource(
                    node_name=str(node_name),
                    description=str(props.get("node.description") or node_name),
                    serial=serial,
                )
            )
        elif obj.get("type") == "PipeWire:Interface:Metadata":
            metadata = info.get("metadata") or []
            if not isinstance(metadata, list):
                continue
            for entry in metadata:
                if not isinstance(entry, dict) or entry.get("key") not in _DEFAULT_SINK_KEYS:
                    continue
                value = entry.get("value")
                if isinstance(value, dict) and value.get("name"):
                    default_names.add(str(value["name"]))

    sinks.sort(key=lambda source: source.serial)

    # Two sinks can share a description; include the node name so entries and
    # stored device names stay resolvable.
    description_counts: dict = {}
    for source in sinks:
        description_counts[source.description] = description_counts.get(source.description, 0) + 1
    labelled: List[PipeWireSource] = []
    for source in sinks:
        label = source.description
        if description_counts.get(source.description, 0) > 1:
            label = f"{source.description} ({source.node_name})"
        labelled.append(
            PipeWireSource(
                node_name=source.node_name,
                description=source.description,
                serial=source.serial,
                is_default=source.node_name in default_names,
                label=label,
            )
        )
    return labelled


def _parse_non_negative_int(value: object) -> Optional[int]:
    """Parse a non-negative integer from an int or ASCII-digit string."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isascii() and stripped.isdigit():
            return int(stripped)
    return None


def _clean_description(value: object) -> str:
    """Return a single-line trimmed description string, or empty if invalid."""
    if not isinstance(value, str):
        return ""
    return re.sub(r"[\r\n\t]+", " ", value).strip()


def _extract_node_description(props: Mapping[str, object]) -> str:
    """Return the first non-empty readable description on a PipeWire node."""
    for key in ("node.description", "node.nick"):
        cleaned = _clean_description(props.get(key))
        if cleaned:
            return cleaned
    return ""


def _parse_alsa_hw_path(path: object, known_card: Optional[int] = None) -> Optional[str]:
    """Parse an ALSA ``api.alsa.path`` into ``hw:C,D`` when it names a hardware PCM.

    Handles ``hw:C,D``, ``hw:C,D,S``, ``plughw:C,D``, ``hw:CARD=...,DEV=...``,
    and UCM paths such as ``_ucm0001.hw:sofhdadsp,6`` when ``known_card``
    supplies the numeric card index. Non-hw paths like ``front:0`` and
    card-only paths like ``hw:0`` return ``None``.
    """
    if not isinstance(path, str):
        return None
    match = _ALSA_HW_PATH_PREFIX.match(path.strip())
    if not match:
        return None
    rest = match.group(1).strip()
    if "=" in rest:
        pairs: Dict[str, str] = {}
        for part in rest.split(","):
            key, sep, value = part.partition("=")
            if not sep:
                return None
            pairs[key.strip().upper()] = value.strip()
        dev_val = _parse_non_negative_int(pairs.get("DEV"))
        if dev_val is None:
            return None
        card_raw = pairs.get("CARD")
        card_val = _parse_non_negative_int(card_raw)
        if card_val is None and card_raw:
            card_val = known_card
        if card_val is None:
            return None
        return f"hw:{card_val},{dev_val}"

    parts = [part.strip() for part in rest.split(",")]
    if len(parts) not in (2, 3):
        return None
    if len(parts) == 3 and _parse_non_negative_int(parts[2]) is None:
        return None
    dev_val = _parse_non_negative_int(parts[1])
    if dev_val is None:
        return None
    card_val = _parse_non_negative_int(parts[0])
    if card_val is None and parts[0]:
        card_val = known_card
    if card_val is None:
        return None
    return f"hw:{card_val},{dev_val}"


def _parse_alsa_capture_descriptions(objects: object) -> Dict[str, str]:
    """Map ALSA hardware addresses (``hw:C,D``) to PipeWire capture descriptions.

    PortAudio names ALSA devices after the driver's card and PCM names, which
    are often cryptic (``sof-hda-dsp: - (hw:0,6)``). PipeWire describes the
    same PCM through ``node.description`` ("Digital Microphone"), and its ALSA
    nodes carry the card and device numbers that make up the ``hw:`` address.
    """
    if not isinstance(objects, list):
        return {}

    # Map PipeWire Device object ids to their ALSA card index so UCM nodes
    # whose api.alsa.path uses a card name (e.g. ``hw:sofhdadsp,6``) can still
    # resolve their numeric card if it is omitted on the node itself.
    device_cards: Dict[int, int] = {}
    for obj in objects:
        if not isinstance(obj, dict) or obj.get("type") != "PipeWire:Interface:Device":
            continue
        obj_id = _parse_non_negative_int(obj.get("id"))
        info = obj.get("info") or {}
        props = info.get("props") if isinstance(info, dict) else None
        if obj_id is None or not isinstance(props, dict):
            continue
        for key in ("alsa.card", "api.alsa.pcm.card"):
            card_num = _parse_non_negative_int(props.get(key))
            if card_num is not None:
                device_cards[obj_id] = card_num
                break

    descriptions: Dict[str, str] = {}
    for obj in objects:
        if not isinstance(obj, dict) or obj.get("type") != "PipeWire:Interface:Node":
            continue
        info = obj.get("info") or {}
        props = info.get("props") if isinstance(info, dict) else None
        if not isinstance(props, dict) or props.get("media.class") not in _CAPTURE_CLASSES:
            continue
        description = _extract_node_description(props)
        if not description:
            continue

        card: Optional[int] = None
        for key in ("alsa.card", "api.alsa.pcm.card"):
            card = _parse_non_negative_int(props.get(key))
            if card is not None:
                break
        if card is None:
            dev_id = _parse_non_negative_int(props.get("device.id"))
            if dev_id is not None:
                card = device_cards.get(dev_id)

        device: Optional[int] = None
        for key in ("alsa.device", "api.alsa.pcm.device"):
            device = _parse_non_negative_int(props.get(key))
            if device is not None:
                break

        address: Optional[str] = None
        if card is not None and device is not None:
            address = f"hw:{card},{device}"
        else:
            address = _parse_alsa_hw_path(props.get("api.alsa.path"), known_card=card)
        if address:
            descriptions.setdefault(address, description)
    return descriptions


#: pw-dump failures already logged; the device list is re-read on every
#: Settings refresh, so each distinct failure is reported once per process.
_reported_pw_dump_failures: Set[str] = set()


def _report_pw_dump_failure(reason: str) -> None:
    if reason in _reported_pw_dump_failures:
        return
    _reported_pw_dump_failures.add(reason)
    logger.warning(
        "pw-dump failed (%s); system-audio sources are unavailable."
        " In a Flatpak this usually means the PipeWire socket is not shared"
        " (--filesystem=xdg-run/pipewire-0).",
        reason,
    )


def _load_pw_dump(runner: Optional[CommandRunner] = None) -> Optional[object]:
    """Run ``pw-dump`` and parse its JSON, or None when that is not possible."""
    runner = runner or _run_host_command
    try:
        code, stdout, stderr = runner(["pw-dump"])
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        logger.debug("pw-dump failed: %s", exc)
        return None
    if code != 0:
        # First stderr line only: the full graph or a long trace is not useful here.
        first_line = next((line.strip() for line in stderr.splitlines() if line.strip()), "")
        _report_pw_dump_failure(
            f"exit {code}: {first_line[:200]}" if first_line else f"exit {code}"
        )
        return None
    if not stdout.strip():
        _report_pw_dump_failure("empty output")
        return None
    try:
        objects: object = json.loads(stdout)
    except ValueError:
        _report_pw_dump_failure("output is not valid JSON")
        return None
    return objects


def get_system_audio_sources(
    runner: Optional[CommandRunner] = None,
    which: Optional[Which] = None,
) -> List[PipeWireSource]:
    """List PipeWire sinks whose monitor can be captured, in stable order.

    Returns an empty list when ``pw-dump`` is missing, the daemon is not
    running, or the output cannot be parsed — PipeWire absent must never break
    microphone enumeration.
    """
    which = which or shutil.which
    # Both tools are required: pw-dump enumerates, pw-record captures. A
    # system missing pw-record would otherwise list sources that can never
    # be opened.
    if which("pw-dump") is None or which("pw-record") is None:
        return []
    objects = _load_pw_dump(runner)
    if objects is None:
        return []
    return _parse_pw_dump(objects)


def get_alsa_capture_descriptions(
    runner: Optional[CommandRunner] = None,
    which: Optional[Which] = None,
) -> Dict[str, str]:
    """Readable names for ALSA capture devices, keyed by ``hw:C,D`` address.

    Empty when ``pw-dump`` is missing or the daemon does not answer; callers
    then keep PortAudio's own names.
    """
    which = which or shutil.which
    if which("pw-dump") is None:
        return {}
    objects = _load_pw_dump(runner)
    if objects is None:
        return {}
    return _parse_alsa_capture_descriptions(objects)


def has_alsa_hw_address(device_name: str) -> bool:
    """Whether a PortAudio device name ends with an ALSA ``(hw:C,D)`` address."""
    return bool(_PORTAUDIO_HW_SUFFIX.search(device_name or ""))


def friendly_device_label(device_name: str, descriptions: Mapping[str, str]) -> str:
    """Label a PortAudio ALSA device with PipeWire's description when one is known.

    ``sof-hda-dsp: - (hw:0,6)`` becomes ``Digital Microphone (hw:0,6)``. The
    ``hw:`` address stays in the label so two inputs that share a description
    remain distinguishable. Names without an address, or with no matching
    description, are returned unchanged. The label is for display only: the
    PortAudio name is still what Settings saves and resolves.
    """
    match = _PORTAUDIO_HW_SUFFIX.search(device_name or "")
    if not match:
        return device_name
    address = f"hw:{int(match.group(1))},{int(match.group(2))}"
    description = _clean_description(descriptions.get(address))
    if not description:
        return device_name
    suffix = f"({address})"
    if description.endswith(suffix):
        return description
    return f"{description} {suffix}"


def pipewire_available(which: Optional[Which] = None) -> bool:
    """Whether the host has the PipeWire command-line tools needed to capture."""
    which = which or shutil.which
    return which("pw-dump") is not None and which("pw-record") is not None


def is_pipewire_device_index(device_index: Optional[int]) -> bool:
    """Whether a device index falls in the PipeWire (system-audio) range."""
    return (
        isinstance(device_index, int)
        and not isinstance(device_index, bool)
        and PIPEWIRE_INDEX_FLOOR <= device_index <= PIPEWIRE_INDEX_BASE
    )


def is_pipewire_device(device_index: Optional[int], device_name: Optional[str]) -> bool:
    """Whether a stored device selection refers to a PipeWire source."""
    if is_pipewire_device_index(device_index):
        return True
    return bool(device_name) and str(device_name).startswith(SYSTEM_AUDIO_PREFIX)


def _source_at_position(
    device_index: Optional[int], sources: List[PipeWireSource]
) -> Optional[PipeWireSource]:
    """Return the source at a stored negative index position, if in range."""
    if device_index is None or not is_pipewire_device_index(device_index):
        return None
    position = PIPEWIRE_INDEX_BASE - device_index
    if 0 <= position < len(sources):
        return sources[position]
    return None


def _resolve_by_stored_name(
    device_name: str,
    device_index: Optional[int],
    sources: List[PipeWireSource],
) -> Optional[PipeWireSource]:
    """Match a stored display name to a live source by stable identifiers.

    Match order, strongest evidence first:

    1. Exact ``display_name`` equality.
    2. ``node.description`` equality on the stored remainder. When several
       sources share the description (dedup labels changed since the name was
       stored), the stored index position disambiguates: a sink added later
       gets a higher ``object.serial`` and sorts after the original.
    3. A trailing ``(node.name)`` — the dedup format written when two sinks
       shared a description. ``node.name`` is stable across description
       changes, so a renamed sink still resolves. Description matching runs
       first so a description that itself ends in parentheses is not
       mistaken for the suffix.
    """
    for source in sources:
        if source.display_name == device_name:
            return source
    remainder = device_name
    if remainder.startswith(SYSTEM_AUDIO_PREFIX):
        remainder = remainder[len(SYSTEM_AUDIO_PREFIX) :]
    matches = [s for s in sources if s.description == remainder]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        positioned = _source_at_position(device_index, sources)
        if positioned in matches:
            return positioned
        return None  # Genuinely ambiguous — refuse rather than guess.
    if remainder.endswith(")") and " (" in remainder:
        node_part = remainder.rpartition(" (")[2][:-1]
        node_matches = [s for s in sources if s.node_name == node_part]
        if len(node_matches) == 1:
            return node_matches[0]
    return None


def resolve_pipewire_source(
    device_index: Optional[int],
    device_name: Optional[str],
    sources: Optional[List[PipeWireSource]] = None,
) -> Optional[PipeWireSource]:
    """Resolve a stored selection to a live PipeWire source.

    A stored name that no longer resolves returns ``None`` rather than
    falling back to a positional index: index positions shift as sinks come
    and go, and guessing wrong would capture a different device. The index
    fallback only applies when no name was stored (legacy selections).
    """
    if sources is None:
        sources = get_system_audio_sources()
    if device_name:
        return _resolve_by_stored_name(device_name, device_index, sources)
    return _source_at_position(device_index, sources)


class PipeWireCaptureSource:
    """``CaptureSource`` over a PipeWire sink monitor via ``pw-record``.

    ``pw-record ... -`` emits raw s16 PCM on stdout at the rate/channels the
    dictation loop already expects (mono 16 kHz by default), so no downmixing
    or resampling is needed. ``read_chunk`` raises ``IOError`` when the
    process dies — the same class of event as a PortAudio device loss, so the
    existing reconnection path applies.

    Attributes:
        device_index: Stored negative device index (see PIPEWIRE_INDEX_BASE).
        device_name: Stored display name, re-resolved first on open.
        audio: Unused — kept None; present for parity with PortAudioCaptureSource.
        stream: The capture process while open, else None.
        sample_rate: Capture rate in Hz.
        channels: Channel count (pw-record is opened mono by default).
        downmix_channel: Always None — the stream is already mono.
    """

    #: Spawns ``pw-record`` itself — the PortAudio instance can be absent.
    requires_pyaudio: bool = False

    _CHUNK_FRAMES = 1024

    def __init__(
        self,
        device_index: Optional[int] = None,
        device_name: Optional[str] = None,
        *,
        sample_rate: int = 16000,
        channels: int = 1,
        popen: Optional[Popen] = None,
        which: Optional[Which] = None,
        runner: Optional[CommandRunner] = None,
    ) -> None:
        self.device_index = device_index
        self.device_name = device_name
        self.last_error: Optional[OSError] = None
        self.audio: Any = None
        self.stream: Optional["subprocess.Popen[bytes]"] = None
        self.sample_rate = sample_rate
        self.channels = channels
        self.downmix_channel: Optional[int] = None
        self.source: Optional[PipeWireSource] = None
        self._popen: Popen = popen or subprocess.Popen
        self._which = which or shutil.which
        self._runner = runner or _run_host_command
        self._raw_flag: Optional[List[str]] = None

    def _pw_record_raw_flag(self) -> List[str]:
        """``["--raw"]`` when this ``pw-record`` needs it for headerless PCM on ``-``.

        From PipeWire 1.3.81, ``-`` uses libsndfile unless ``--raw`` is given, so raw
        PCM output requires that option. Older releases (1.0.x in Ubuntu 24.04, 0.3.x
        in Debian 12) already write raw PCM there and exit on the unknown option.
        Probed once per instance.
        """
        if self._raw_flag is None:
            try:
                _code, out, err = self._runner(["pw-record", "--help"])
                supported = "--raw" in out + err
            except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
                logger.debug("Could not probe pw-record options, assuming --raw: %s", exc)
                supported = True
            self._raw_flag = ["--raw"] if supported else []
        return self._raw_flag

    def open(self, audio: Any = None) -> None:
        """Resolve the PipeWire source and spawn ``pw-record``.

        Args:
            audio: Ignored — present for ``CaptureSource`` parity.

        Raises:
            FileNotFoundError: when ``pw-record`` is not installed.
            IOError: when the stored selection no longer resolves to a source.
        """
        if self.stream is not None:
            return
        if self._which("pw-record") is None:
            raise FileNotFoundError("pw-record is not installed")
        source = resolve_pipewire_source(self.device_index, self.device_name)
        if source is None:
            # Deliberately no PortAudio fallback: silently switching to a
            # microphone would capture the wrong audio.
            raise IOError("PipeWire source is no longer available")
        self.source = source
        self.stream = self._popen(
            [
                "pw-record",
                *self._pw_record_raw_flag(),
                "--format",
                "s16",
                "--rate",
                str(self.sample_rate),
                "--channels",
                str(self.channels),
                "--target",
                source.node_name,
                # capture.sink: without it WirePlumber ignores a sink target and records
                # the default mic. dont-fallback/dont-reconnect: when the sink vanishes
                # pw-record exits (read_chunk raises) instead of moving to another sink.
                "-P",
                "{ stream.capture.sink=true node.dont-fallback=true node.dont-reconnect=true }",
                "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=host_env(),
        )

    def reopen(
        self, audio_instance: Any, should_continue: Optional[Callable[[], bool]] = None
    ) -> bool:
        """Close the current process and spawn a fresh one. True on success."""
        self.last_error = None
        self.close()
        if should_continue is not None and not should_continue():
            return False
        try:
            self.open()
            if should_continue is not None and not should_continue():
                self.close()
                return False
        except (IOError, OSError) as exc:
            self.last_error = exc
            logger.error("PipeWire reconnection failed: %s", exc)
            return False
        return True

    #: Seconds a chunk read may wait for samples before the stream is
    #: declared stalled. pw-record streams continuously — even a silent sink
    #: emits zeros — so a long gap means the process is wedged, not quiet.
    _STALL_TIMEOUT_SECONDS = 5.0

    def read_chunk(self, should_continue: Optional[Callable[[], bool]] = None) -> Optional[bytes]:
        """Return one 1024-frame chunk of mono int16 PCM.

        Raises IOError when the process dies or when no samples arrive within
        ``_STALL_TIMEOUT_SECONDS`` — a blocking ``read`` would keep the
        capture thread (and ``_buffer_lock``) held forever on a wedged
        pw-record, preventing a clean stop. Return None on cancellation.
        """
        if should_continue is not None and not should_continue():
            return None
        process = self.stream
        if process is None or process.stdout is None:
            raise IOError("PipeWire capture stream is not open")
        need = self._CHUNK_FRAMES * self.channels * 2
        try:
            fd = process.stdout.fileno()
        except (OSError, ValueError, AttributeError):
            fd = None
        if not isinstance(fd, int) or fd < 0:
            fd = None
        deadline = time.monotonic() + self._STALL_TIMEOUT_SECONDS
        parts: List[bytes] = []
        remaining = need
        while remaining > 0:
            if should_continue is not None and not should_continue():
                return None
            left = deadline - time.monotonic()
            if left <= 0:
                code = process.poll()
                raise CaptureStalledError(
                    "pw-record stalled: no audio for "
                    f"{self._STALL_TIMEOUT_SECONDS:.0f}s (exit status {code})"
                )
            if fd is not None:
                try:
                    ready, _, _ = select.select(
                        [fd], [], [], min(left, 0.01) if should_continue is not None else left
                    )
                except (OSError, ValueError) as exc:
                    raise IOError(f"PipeWire capture read failed: {exc}") from exc
                if not ready:
                    continue
                if should_continue is not None and not should_continue():
                    return None
                try:
                    chunk = os.read(fd, remaining)
                except OSError as exc:
                    raise IOError(f"PipeWire capture read failed: {exc}") from exc
            else:
                # File-like substitutes without a descriptor (tests) cannot
                # block, so they read directly.
                try:
                    chunk = process.stdout.read(remaining)
                except (OSError, ValueError) as exc:
                    raise IOError(f"PipeWire capture read failed: {exc}") from exc
            if should_continue is not None and not should_continue():
                return None
            if not chunk:
                code = process.poll()
                raise IOError(f"pw-record stopped streaming (exit status {code})")
            parts.append(chunk)
            remaining -= len(chunk)
        return b"".join(parts)

    def close(self) -> None:
        """Terminate the process, reap it (killing if needed), release the pipe."""
        process = self.stream
        if process is None:
            return
        try:
            if process.poll() is None:
                process.terminate()
        except OSError:
            pass
        try:
            process.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except OSError as exc:
                logger.warning("Could not kill stalled pw-record: %s", exc)
            try:
                process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                logger.warning("pw-record did not exit after kill")
            except OSError as exc:
                logger.warning("Error waiting for pw-record after kill: %s", exc)
        except OSError as exc:
            logger.warning("Error waiting for pw-record to exit: %s", exc)
        if process.stdout is not None:
            try:
                process.stdout.close()
            except OSError as exc:
                logger.debug("Error closing pw-record stdout: %s", exc)
        self.stream = None


def _test_pipewire_input(
    device_index: int,
    duration: float = 1.0,
    should_continue: Optional[Callable[[], bool]] = None,
) -> dict:
    """
    Test capture from a PipeWire system-audio source.

    Args:
        device_index: Negative PipeWire source index (see PIPEWIRE_INDEX_BASE)
        duration: How long to record in seconds
        should_continue: Optional predicate; False cancels the test.

    Returns:
        Dictionary in the same shape as :func:`test_audio_input`.
    """
    result = {
        "success": False,
        "device_name": "Unknown",
        "device_index": device_index,
        "sample_count": 0,
        "max_amplitude": 0.0,
        "mean_amplitude": 0.0,
        "has_signal": False,
        "error": None,
    }

    if should_continue is not None and not should_continue():
        result["error"] = "Audio test cancelled"
        return result
    if resolve_pipewire_source(device_index, None) is None:
        result["error"] = "PipeWire system-audio source is not available"
        return result

    source = PipeWireCaptureSource(device_index=device_index)
    try:
        import numpy as np

        if should_continue is not None and not should_continue():
            result["error"] = "Audio test cancelled"
            return result
        source.open()
        result["device_name"] = source.source.display_name if source.source else "Unknown"
        result["sample_rate"] = source.sample_rate
        all_amplitudes = []
        chunks_to_read = max(1, int(source.sample_rate * duration / source._CHUNK_FRAMES))
        for _ in range(chunks_to_read):
            data = source.read_chunk(should_continue=should_continue)
            if data is None:
                result["error"] = "Audio test cancelled"
                break
            audio_data = np.frombuffer(data, dtype=np.int16)
            all_amplitudes.extend(np.abs(audio_data))

        if should_continue is not None and not should_continue():
            result["error"] = "Audio test cancelled"
        if all_amplitudes and result["error"] is None:
            all_amplitudes = np.array(all_amplitudes)
            max_amplitude = float(np.max(all_amplitudes))
            result["success"] = True
            result["sample_count"] = len(all_amplitudes)
            result["max_amplitude"] = max_amplitude
            result["mean_amplitude"] = float(np.mean(all_amplitudes))
            result["has_signal"] = max_amplitude > 200
    except (IOError, OSError) as e:
        result["error"] = f"PipeWire capture failed: {e}"
    except ImportError as e:
        result["error"] = f"Missing dependency: {e}"
    finally:
        source.close()

    return result
