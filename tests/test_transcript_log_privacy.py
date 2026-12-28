"""Dictated text must not reach INFO-or-higher log records.

INFO goes to the systemd journal (and the in-app log viewer) by default, so a
transcript logged there persists on disk without the user opting in.
Transcript content belongs at DEBUG; INFO may carry the length only.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "vocalinux"

# Variables that hold dictated text in the recognition and injection paths.
TRANSCRIPT_NAMES = {"text", "transcript", "final_text", "transcription"}
LOUD_LEVELS = {"info", "warning", "error", "critical", "exception"}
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


def loud_transcript_logs(source: str) -> list[int]:
    """Line numbers of logger.info/warning/... calls that format dictated text."""
    hits = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        func = node.func
        if func.attr not in LOUD_LEVELS:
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
        for line in loud_transcript_logs((SRC / module).read_text(encoding="utf-8"))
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
