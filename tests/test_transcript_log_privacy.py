"""Dictated text must not reach INFO-or-higher log records.

INFO goes to the systemd journal (and the in-app log viewer) by default, so a
transcript logged there persists on disk without the user opting in.
Transcript content belongs at DEBUG; INFO may carry the length only.
"""

import ast
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from vocalinux.text_injection.text_injector import DesktopEnvironment, TextInjector

SRC = Path(__file__).resolve().parents[1] / "src" / "vocalinux"

# Variables that hold dictated text in the recognition and injection paths.
TRANSCRIPT_NAMES = {"text", "transcript", "final_text", "transcription"}
LOUD_LEVELS = {"info", "warning", "error", "critical", "exception"}
ALL_LEVELS = LOUD_LEVELS | {"debug"}
# The IBus engine runs as a subprocess that always logs at DEBUG into
# engine.stderr.log, so DEBUG is persisted there too.
ALWAYS_PERSISTED_MODULES = {"text_injection/ibus_engine.py"}
MODULES = sorted(str(path.relative_to(SRC)) for path in SRC.rglob("*.py"))


def _len_arguments(node: ast.AST) -> set[int]:
    """ids of every node nested inside a len(...) call under ``node``."""
    inside: set[int] = set()
    for call in ast.walk(node):
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name):
            if call.func.id == "len":
                for arg in call.args:
                    inside.update(id(n) for n in ast.walk(arg))
    return inside


def _references_transcript(node: ast.AST) -> bool:
    """True when ``node`` formats a transcript variable other than via len()."""
    measured = _len_arguments(node)
    return any(
        isinstance(child, ast.Name) and child.id in TRANSCRIPT_NAMES and id(child) not in measured
        for child in ast.walk(node)
    )


def loud_transcript_logs(source: str, levels: set[str] = LOUD_LEVELS) -> list[int]:
    """Line numbers of logger calls at ``levels`` that format dictated text."""
    hits = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        func = node.func
        if func.attr not in levels:
            continue
        if not (isinstance(func.value, ast.Name) and func.value.id == "logger"):
            continue
        if any(_references_transcript(arg) for arg in node.args):
            hits.append(node.lineno)
    return hits


def test_transcripts_are_not_logged_above_debug() -> None:
    hits = [
        f"{module}:{line}"
        for module in MODULES
        for line in loud_transcript_logs(
            (SRC / module).read_text(encoding="utf-8"),
            ALL_LEVELS if module in ALWAYS_PERSISTED_MODULES else LOUD_LEVELS,
        )
    ]
    assert not hits, (
        f"Dictated text logged at INFO or above: {hits}. "
        "Log len(text) at INFO and the text itself with logger.debug"
    )


def test_scan_covers_the_transcript_paths() -> None:
    for module in (
        "speech_recognition/recognition_manager.py",
        "speech_recognition/engines/faster_whisper_engine.py",
        "text_injection/text_injector.py",
        "text_injection/ibus_engine.py",
    ):
        assert module in MODULES


def test_checker_flags_transcripts_but_not_lengths() -> None:
    sample = (
        "logger.info(f\"heard: '{text}'\")\n"
        "logger.info('heard %r', text)\n"
        "logger.info('heard %d chars', len(text))\n"
        "logger.debug('heard %r', text)\n"
        "logger.warning(f'preview {text[:20]}')\n"
    )
    assert loud_transcript_logs(sample) == [1, 2, 5]


def test_checker_flags_debug_only_when_asked() -> None:
    sample = "logger.debug(f'Injecting text: {text[:50]}...')\n"
    assert loud_transcript_logs(sample) == []
    assert loud_transcript_logs(sample, ALL_LEVELS) == [1]


def test_process_errors_are_described_without_their_arguments() -> None:
    import subprocess

    from vocalinux.text_injection.text_injector import _describe_process_error

    secret = "my dictated sentence"
    failed = subprocess.CalledProcessError(1, ["/usr/bin/wtype", "--", secret], stderr="boom")
    timed_out = subprocess.TimeoutExpired(["xdotool", "type", "--", secret], 5)

    assert _describe_process_error(failed) == "wtype exited with status 1"
    assert _describe_process_error(timed_out) == "xdotool timed out after 5s"
    assert secret not in _describe_process_error(failed)
    assert _describe_process_error(ValueError("bad")) == "ValueError: bad"


def _bare_injector(environment: "DesktopEnvironment") -> "TextInjector":
    import threading
    from unittest.mock import MagicMock

    from vocalinux.text_injection.text_injector import TextInjector

    injector = TextInjector.__new__(TextInjector)
    injector._state_lock = threading.Lock()
    injector._abort_injections = threading.Event()
    injector.environment = environment
    injector.wayland_tool = "wtype"
    injector.last_typed_count = 0
    injector._backend_pin = ("auto", None)
    injector._ibus_injector = None
    injector._log_current_window_info = MagicMock()
    injector._should_copy_to_clipboard = MagicMock(return_value=False)
    return injector


@pytest.mark.parametrize("wayland", [False, True])
@pytest.mark.parametrize("kind", ["failed", "timeout", "partial"])
def test_injection_failure_logs_do_not_contain_the_text(
    caplog: pytest.LogCaptureFixture, wayland: bool, kind: str
) -> None:
    import logging
    import subprocess
    from unittest.mock import patch

    from vocalinux.text_injection.text_injector import DesktopEnvironment, _PartiallyTyped

    secret = "please never log this sentence"
    tool = "wtype" if wayland else "xdotool"
    cmd = [tool, "--", secret]
    error: Exception
    if kind == "timeout":
        error = subprocess.TimeoutExpired(cmd, 5)
    elif kind == "partial":
        error = _PartiallyTyped(3, subprocess.CalledProcessError(1, cmd, stderr="err"))
    else:
        error = subprocess.CalledProcessError(1, cmd, stderr="err")

    injector = _bare_injector(DesktopEnvironment.WAYLAND if wayland else DesktopEnvironment.X11)
    method = "_inject_with_wayland_tool" if wayland else "_inject_with_xdotool"
    with (
        patch.object(injector, method, side_effect=error),
        patch.object(injector, "_copy_to_clipboard", return_value=False),
        patch("vocalinux.text_injection.text_injector.shutil.which", return_value=None),
        patch("vocalinux.ui.audio_feedback.play_error_sound"),
        caplog.at_level(logging.DEBUG, logger="vocalinux"),
    ):
        assert injector.inject_text(secret) is False

    loud = [r for r in caplog.records if r.levelno >= logging.INFO]
    assert any(tool in r.getMessage() for r in loud), [r.getMessage() for r in loud]
    for record in loud:
        assert secret not in record.getMessage()
        if record.exc_info:
            assert secret not in str(record.exc_info[1])
