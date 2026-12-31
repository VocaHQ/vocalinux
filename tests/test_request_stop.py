"""Non-blocking stop requests (request_stop) and their ordering with other commands.

D-Bus Stop/Toggle and the tray menu run on the GTK main loop, which must not wait
for the final transcription. These tests use a real SpeechRecognitionManager with
a transcriber and stop workers that can be held at known points.
"""

import threading
import time
from typing import Callable, Generator, Optional
from unittest.mock import MagicMock, patch

import pytest

import vocalinux.speech_recognition.recognition_manager as recognition_module
from vocalinux.common_types import RecognitionState
from vocalinux.speech_recognition.recognition_manager import SpeechRecognitionManager

STOP_WORKER = "recognition-stop"
TEXT = "spoken text"


class _Rig:
    """A real manager whose final transcription and stop workers can be held."""

    def __init__(self) -> None:
        duck = MagicMock()
        duck.enabled.return_value = False
        with patch.object(SpeechRecognitionManager, "_init_whispercpp"):
            manager = SpeechRecognitionManager(
                engine="whisper_cpp", model_size="small", language="en-us", playback_duck=duck
            )
        manager.model = MagicMock()
        manager._model_initialized = True
        manager._voice_commands_enabled = False
        self.manager = manager
        self.delivered: list[str] = []
        self.transcriber_started = threading.Event()
        self.release_transcriber = threading.Event()
        self.hold_stop = False
        self.stop_entered = threading.Event()
        self.release_stop = threading.Event()
        self.idle = threading.Event()
        self.processing = threading.Event()
        self.recognition_threads: list[threading.Thread] = []
        # Every stop worker this manager started, recorded by the fixture's Thread.start hook.
        self.stop_threads: list[threading.Thread] = []
        self.held_stop: Optional[threading.Thread] = None
        self.held_stop_returned = threading.Event()
        # Waits in worker threads report timeouts here; the test thread asserts on them.
        self.timeouts: list[str] = []
        # When set, the IDLE state callback blocks until this event, like slow IDLE work.
        self.block_idle: Optional[threading.Event] = None
        self.in_idle_callback = threading.Event()
        manager.register_text_callback(self.delivered.append)
        manager.register_state_callback(self._on_state)
        manager._transcribe_with_whispercpp = self._transcribe
        original_stop = manager.stop_recognition

        def stop_recognition() -> None:
            current = threading.current_thread()
            if not (self.hold_stop and current in self.stop_threads and self.held_stop is None):
                original_stop()
                return
            self.held_stop = current
            self.stop_entered.set()
            if not self.release_stop.wait(timeout=5.0):
                self.timeouts.append("release_stop")
            original_stop()
            self.held_stop_returned.set()

        manager.stop_recognition = stop_recognition  # type: ignore[method-assign]

    def _on_state(self, state: RecognitionState) -> None:
        if state is RecognitionState.IDLE:
            self.idle.set()
            block = self.block_idle
            if block is not None:
                self.in_idle_callback.set()
                if not block.wait(timeout=5.0):
                    self.timeouts.append("block_idle")
        elif state is RecognitionState.PROCESSING:
            self.processing.set()

    def _transcribe(self, _audio: list[bytes], _language: Optional[str] = None) -> str:
        self.transcriber_started.set()
        if not self.release_transcriber.wait(timeout=5.0):
            self.timeouts.append("release_transcriber")
        return TEXT

    def start(self, speech: bool = True) -> threading.Thread:
        """Start a session; with speech, stopping it queues one final segment."""
        manager = self.manager
        capture_started = threading.Event()

        def record_audio() -> None:
            capture_started.set()
            while manager.should_record:
                time.sleep(0.005)

        manager._record_audio = record_audio
        self.idle.clear()
        self.processing.clear()
        with patch.object(manager, "_arm_playback_duck"):
            assert manager.start_recognition()
        assert capture_started.wait(timeout=1.0)
        if speech:
            with manager._buffer_lock:
                manager.audio_buffer = [b"speech"]
                manager._recording_segment_has_speech = True
        worker = manager.recognition_thread
        assert worker is not None
        self.recognition_threads.append(worker)
        return worker

    def join_all(self) -> None:
        """Wait for every stop and recognition worker; fail if one is stuck or timed out."""
        for worker in self.stop_threads + self.recognition_threads:
            worker.join(timeout=3.0)
            assert not worker.is_alive(), f"{worker.name} did not finish"
        if self.held_stop is not None:
            assert self.held_stop_returned.is_set(), "held stop worker never returned"
        assert self.timeouts == []

    def close(self) -> None:
        """Release everything held and end any live session, even after a failed assertion."""
        if self.block_idle is not None:
            self.block_idle.set()
        self.release_stop.set()
        self.release_transcriber.set()
        manager = self.manager
        if manager.state is not RecognitionState.IDLE:
            manager.cancel_transcription()
        if manager.should_record:
            manager.stop_recognition()
        for worker in self.stop_threads + self.recognition_threads:
            worker.join(timeout=3.0)
        for worker in (manager.audio_thread, manager.recognition_thread):
            if worker is not None:
                worker.join(timeout=1.0)


@pytest.fixture
def rig() -> Generator[_Rig, None, None]:
    """A _Rig with start/stop cues silenced, closed after the test."""
    real_start = threading.Thread.start
    rigs: list[_Rig] = []

    def start(thread: threading.Thread) -> None:
        if thread.name == STOP_WORKER and rigs:
            rigs[0].stop_threads.append(thread)
        real_start(thread)

    with patch.object(recognition_module, "play_start_sound"):
        with patch.object(recognition_module, "play_stop_sound"):
            with patch.object(threading.Thread, "start", start):
                rig = _Rig()
                rigs.append(rig)
                try:
                    yield rig
                finally:
                    rig.close()


def _watch_stop_complete_wait(session: object) -> threading.Event:
    """Return an event set when someone starts waiting on the session's stop_complete."""
    waiting = threading.Event()
    stop_complete = session.stop_complete  # type: ignore[attr-defined]
    real_wait = stop_complete.wait

    def wait(timeout: Optional[float] = None) -> bool:
        waiting.set()
        return real_wait(timeout)

    stop_complete.wait = wait
    return waiting


def _tray_class() -> type:
    """Import the tray lazily: importing it at collection time pins the gi mock other files swap."""
    from vocalinux.ui.tray_indicator import TrayIndicator

    return TrayIndicator


def _tray(manager: SpeechRecognitionManager) -> MagicMock:
    """A minimal tray stand-in whose handlers run the real TrayIndicator code."""
    fake = MagicMock()
    fake.speech_engine = manager
    fake._ptt_lock = threading.RLock()
    fake._ptt_owner = None
    fake._cancel_if_transcribing = lambda: _tray_class()._cancel_if_transcribing(fake)
    return fake


def _returns_within(call: Callable[[], object], timeout: float = 1.0) -> bool:
    """Run call on a helper thread; True if it returned before the timeout."""
    returned = threading.Event()

    def run() -> None:
        call()
        returned.set()

    threading.Thread(target=run, daemon=True).start()
    return returned.wait(timeout=timeout)


# --- engine -----------------------------------------------------------------


def test_request_stop_returns_before_final_transcription(rig: _Rig) -> None:
    """The caller returns while the final segment is transcribed; text is typed once."""
    rig.start()
    assert _returns_within(rig.manager.request_stop)
    assert rig.transcriber_started.wait(timeout=2.0)
    assert rig.processing.is_set()
    rig.release_transcriber.set()
    assert rig.idle.wait(timeout=3.0)
    rig.join_all()
    assert rig.delivered == [TEXT]


def test_request_stop_when_idle_is_refused(rig: _Rig) -> None:
    """With nothing recording there is nothing to stop and no worker is started."""
    assert rig.manager.request_stop() is False
    assert rig.stop_threads == []


def test_delayed_stop_of_old_session_leaves_new_session_recording(rig: _Rig) -> None:
    """Regression: a stop worker for session A that runs late must not stop session B."""
    rig.hold_stop = True
    rig.start(speech=False)
    session_a = rig.manager._session
    assert rig.manager.request_stop() is True
    assert rig.stop_entered.wait(timeout=1.0)
    # Something else (here: a synchronous stop, as on suspend) ends A first.
    rig.manager.stop_recognition()
    assert rig.manager.state is RecognitionState.IDLE

    rig.start(speech=False)
    session_b = rig.manager._session
    assert session_b is not session_a
    rig.release_stop.set()
    assert len(rig.stop_threads) == 1
    rig.stop_threads[0].join(timeout=3.0)
    assert not rig.stop_threads[0].is_alive()
    # The late worker really ran the original stop and came back without touching B.
    assert rig.held_stop_returned.is_set()
    assert rig.timeouts == []

    assert rig.manager.state is RecognitionState.LISTENING
    assert rig.manager.should_record
    assert session_b.stop_owner is None


def test_stop_worker_that_runs_late_keeps_its_session(rig: _Rig) -> None:
    """A worker that only gets to run after session B began is still bound to A."""
    rig.start(speech=False)
    session_a = rig.manager._session
    gate = threading.Event()
    hooked_start = threading.Thread.start

    def start(thread: threading.Thread) -> None:
        if thread.name == STOP_WORKER:
            run = thread.run

            def gated_run() -> None:
                if not gate.wait(timeout=5.0):
                    rig.timeouts.append("gate")
                run()

            thread.run = gated_run  # type: ignore[method-assign]
        hooked_start(thread)

    with patch.object(threading.Thread, "start", start):
        assert rig.manager.request_stop() is True
    rig.manager.stop_recognition()
    rig.start(speech=False)
    session_b = rig.manager._session
    gate.set()
    rig.stop_threads[0].join(timeout=3.0)
    assert not rig.stop_threads[0].is_alive()
    assert rig.timeouts == []

    assert session_b is not session_a
    assert rig.manager.state is RecognitionState.LISTENING
    assert rig.manager.should_record
    assert session_b.stop_owner is None


def test_request_from_a_stale_session_worker_is_refused(rig: _Rig) -> None:
    """A callback still running for session A cannot stop session B."""
    rig.start(speech=False)
    session_a = rig.manager._session
    rig.manager.stop_recognition()
    rig.start(speech=False)
    results: list[bool] = []

    def stale_callback() -> None:
        rig.manager._worker_session.session = session_a
        results.append(rig.manager.request_stop())

    callback = threading.Thread(target=stale_callback)
    callback.start()
    callback.join(timeout=3.0)
    assert results == [False]
    assert rig.stop_threads == []
    assert rig.manager.state is RecognitionState.LISTENING


def test_request_during_synchronous_stop_is_refused(rig: _Rig) -> None:
    """While a synchronous stop (PTT release, suspend) runs, no stop worker is added."""
    rig.start()
    sync_stop = threading.Thread(target=rig.manager.stop_recognition)
    sync_stop.start()
    assert rig.transcriber_started.wait(timeout=2.0)
    assert rig.manager.request_stop() is False
    assert rig.stop_threads == []

    rig.release_transcriber.set()
    sync_stop.join(timeout=5.0)
    assert not sync_stop.is_alive()
    rig.join_all()
    assert rig.delivered == [TEXT]


def test_request_is_checked_and_marked_under_the_lifecycle_lock(rig: _Rig) -> None:
    """Check and mark happen in one lock section, so concurrent requests cannot both pass."""
    rig.start(speech=False)
    session = rig.manager._session
    real_lock = rig.manager._lifecycle_lock
    caller = threading.current_thread()
    marks: list[tuple[str, bool]] = []

    class SpyLock:
        def __enter__(self) -> None:
            real_lock.__enter__()
            if threading.current_thread() is caller:
                marks.append(("enter", session.stop_requested))

        def __exit__(self, *exc: object) -> None:
            if threading.current_thread() is caller:
                marks.append(("exit", session.stop_requested))
            real_lock.__exit__(*exc)

    rig.manager._lifecycle_lock = SpyLock()  # type: ignore[assignment]
    try:
        assert rig.manager.request_stop() is True
    finally:
        rig.manager._lifecycle_lock = real_lock
    assert marks[:2] == [("enter", False), ("exit", True)]
    rig.join_all()


def test_one_pending_stop_per_session(rig: _Rig) -> None:
    """Repeated requests for one session start a single worker."""
    rig.hold_stop = True
    rig.start()
    assert rig.manager.request_stop() is True
    assert rig.stop_entered.wait(timeout=1.0)
    assert [rig.manager.request_stop() for _ in range(3)] == [False, False, False]
    assert len(rig.stop_threads) == 1

    rig.release_stop.set()
    assert rig.transcriber_started.wait(timeout=2.0)
    # The stop owner is elected now; still no second worker.
    assert rig.manager.request_stop() is False
    rig.release_transcriber.set()
    assert rig.idle.wait(timeout=3.0)
    rig.join_all()
    assert len(rig.stop_threads) == 1
    assert rig.delivered == [TEXT]


def test_stop_worker_start_failure_stops_on_caller(
    rig: _Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """If no thread can be started, the stop runs on the caller instead of being lost."""
    rig.start(speech=False)
    session = rig.manager._session
    real_start = threading.Thread.start

    def start(thread: threading.Thread) -> None:
        if thread.name == STOP_WORKER:
            raise RuntimeError("can't start new thread")
        real_start(thread)

    with patch.object(threading.Thread, "start", start):
        assert rig.manager.request_stop() is True

    assert rig.manager.state is RecognitionState.IDLE
    assert not rig.manager.should_record
    assert session.stop_requested is False
    assert "Could not start a stop worker" in caplog.text


def test_stop_worker_error_is_logged(rig: _Rig, caplog: pytest.LogCaptureFixture) -> None:
    """An exception inside the stop worker is logged with its traceback, not swallowed."""
    rig.start(speech=False)
    session = rig.manager._session

    with patch.object(rig.manager, "_stop_session", side_effect=ValueError("boom")):
        assert rig.manager.request_stop() is True
        assert len(rig.stop_threads) == 1
        rig.stop_threads[0].join(timeout=3.0)

    assert "Error while stopping recognition" in caplog.text
    assert "ValueError: boom" in caplog.text
    assert session.stop_requested is False
    # Finish the handoff the failure skipped so the recognition worker exits.
    rig.manager._stop_session(session)
    rig.join_all()


def test_cancel_before_stop_worker_elects_owner(rig: _Rig) -> None:
    """Cancel that wins the race stops the session itself; nothing is transcribed."""
    rig.hold_stop = True
    rig.start()
    assert rig.manager.request_stop() is True
    assert rig.stop_entered.wait(timeout=1.0)
    assert rig.manager.cancel_transcription() is True
    assert rig.idle.is_set()

    rig.release_stop.set()
    rig.join_all()
    assert not rig.transcriber_started.is_set()
    assert rig.delivered == []
    assert rig.manager.state is RecognitionState.IDLE


def test_cancel_after_stop_worker_elects_owner(rig: _Rig) -> None:
    """Cancel during the final transcription discards its text once the worker ends."""
    rig.start()
    assert rig.manager.request_stop() is True
    assert rig.transcriber_started.wait(timeout=2.0)
    assert rig.manager.cancel_transcription() is True
    assert rig.idle.is_set()

    rig.release_transcriber.set()
    rig.join_all()
    assert rig.delivered == []
    assert rig.manager.state is RecognitionState.IDLE


def test_suspend_while_stop_worker_finishes_then_record_again(rig: _Rig) -> None:
    """A synchronous stop (suspend) during a requested stop waits for it, then B records.

    Covers the synchronous stop only, not the whole suspend and resume flow.
    """
    rig.start()
    session = rig.manager._session
    assert rig.manager.request_stop() is True
    assert rig.transcriber_started.wait(timeout=2.0)

    waiting = threading.Event()
    real_wait = session.stop_complete.wait

    def wait(timeout: Optional[float] = None) -> bool:
        waiting.set()
        return real_wait(timeout)

    session.stop_complete.wait = wait  # type: ignore[method-assign]
    returned = threading.Event()
    complete_at_return: list[bool] = []

    def suspend_stop() -> None:
        rig.manager.stop_recognition()
        complete_at_return.append(session.stop_complete.is_set())
        returned.set()

    suspend = threading.Thread(target=suspend_stop)
    suspend.start()
    assert waiting.wait(timeout=2.0), "suspend's stop did not wait for the running stop"
    assert not returned.is_set()
    rig.release_transcriber.set()
    suspend.join(timeout=5.0)
    assert not suspend.is_alive()
    assert complete_at_return == [True]
    rig.join_all()
    assert rig.delivered == [TEXT]
    assert rig.manager.state is RecognitionState.IDLE

    rig.start(speech=False)
    assert rig.manager.state is RecognitionState.LISTENING
    assert rig.manager.should_record


# --- tray handlers on the GTK main loop -------------------------------------


def test_tray_stop_returns_while_final_transcription_runs(rig: _Rig) -> None:
    """D-Bus Stop / menu Stop return at once; PROCESSING is published before IDLE."""
    TrayIndicator = _tray_class()
    rig.start()
    fake = _tray(rig.manager)
    assert _returns_within(lambda: TrayIndicator._external_stop(fake))
    assert rig.transcriber_started.wait(timeout=2.0)
    assert rig.processing.is_set() and not rig.idle.is_set()
    rig.release_transcriber.set()
    assert rig.idle.wait(timeout=3.0)
    rig.join_all()
    assert rig.delivered == [TEXT]


def test_tray_start_during_stop_is_ignored(rig: _Rig) -> None:
    """Start while the previous session is still stopping does not open a new one."""
    TrayIndicator = _tray_class()
    rig.start()
    session_a = rig.manager._session
    fake = _tray(rig.manager)
    TrayIndicator._external_stop(fake)
    assert rig.transcriber_started.wait(timeout=2.0)
    TrayIndicator._external_start(fake)
    assert rig.manager._session is session_a

    rig.release_transcriber.set()
    assert rig.idle.wait(timeout=3.0)
    rig.join_all()
    assert rig.manager._session is session_a
    assert rig.manager.state is RecognitionState.IDLE
    assert rig.delivered == [TEXT]


def test_tray_toggle_before_stop_owner_adds_no_worker(rig: _Rig) -> None:
    """Toggle while the requested stop has not started yet is a no-op."""
    TrayIndicator = _tray_class()
    rig.hold_stop = True
    rig.start()
    fake = _tray(rig.manager)
    TrayIndicator._external_stop(fake)
    assert rig.stop_entered.wait(timeout=1.0)
    TrayIndicator._toggle_recognition(fake)
    assert len(rig.stop_threads) == 1

    rig.release_stop.set()
    assert rig.transcriber_started.wait(timeout=2.0)
    rig.release_transcriber.set()
    assert rig.idle.wait(timeout=3.0)
    rig.join_all()
    assert rig.delivered == [TEXT]


def test_tray_toggle_during_final_transcription_cancels(rig: _Rig) -> None:
    """Toggle while the last words are transcribed cancels them, like the shortcut (#991)."""
    TrayIndicator = _tray_class()
    rig.start()
    fake = _tray(rig.manager)
    TrayIndicator._external_stop(fake)
    assert rig.transcriber_started.wait(timeout=2.0)
    TrayIndicator._toggle_recognition(fake)
    assert rig.idle.is_set()

    rig.release_transcriber.set()
    rig.join_all()
    assert rig.delivered == []


def test_tray_toggle_after_stop_finished_starts_new_session(rig: _Rig) -> None:
    """Toggle once the stop has finished starts the next recording."""
    TrayIndicator = _tray_class()
    rig.start(speech=False)
    session_a = rig.manager._session
    fake = _tray(rig.manager)
    TrayIndicator._external_stop(fake)
    assert rig.idle.wait(timeout=3.0)
    rig.join_all()

    TrayIndicator._toggle_recognition(fake)
    assert rig.manager._session is not session_a
    assert rig.manager.state is RecognitionState.LISTENING


def test_tray_cancel_then_stop_types_nothing(rig: _Rig) -> None:
    """Cancel first, then Stop: the stop finds nothing to do."""
    TrayIndicator = _tray_class()
    rig.start()
    fake = _tray(rig.manager)
    TrayIndicator._on_cancel_transcription_clicked(fake, None)
    assert rig.idle.is_set()
    TrayIndicator._external_stop(fake)
    rig.join_all()
    assert rig.stop_threads == []
    assert not rig.transcriber_started.is_set()
    assert rig.delivered == []


def test_tray_start_while_stop_runs_idle_callbacks_is_refused_and_logged(
    rig: _Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """Start seen after IDLE but before Stop has finished is refused at once, with a log line.

    The handler runs on the GTK loop, so it must not wait for the held IDLE callback.
    A Start once that Stop has finished works.
    """
    TrayIndicator = _tray_class()
    fake = _tray(rig.manager)
    rig.start(speech=False)
    session_a = rig.manager._session
    rig.block_idle = threading.Event()
    TrayIndicator._external_stop(fake)
    assert rig.in_idle_callback.wait(timeout=2.0)
    assert rig.manager.state is RecognitionState.IDLE
    assert not session_a.stop_complete.is_set()

    results: list[bool] = []
    with caplog.at_level("INFO"):
        assert _returns_within(lambda: results.append(rig.manager.start_recognition()))
        assert "previous stop is finishing" in caplog.text
        caplog.clear()
        assert _returns_within(lambda: TrayIndicator._external_start(fake))
        assert "previous stop is finishing" in caplog.text
    assert results == [False]
    assert rig.manager._session is session_a

    rig.block_idle.set()
    rig.join_all()
    assert rig.manager._session is session_a
    assert rig.manager.state is RecognitionState.IDLE
    TrayIndicator._external_start(fake)
    assert rig.manager._session is not session_a
    assert rig.manager.state is RecognitionState.LISTENING


def test_tray_start_after_stop_then_cancel_starts_at_once(rig: _Rig) -> None:
    """Stop, Cancel, Start: the cancelled session restarts while its transcription still runs."""
    TrayIndicator = _tray_class()
    rig.start()
    session_a = rig.manager._session
    fake = _tray(rig.manager)
    TrayIndicator._external_stop(fake)
    assert rig.transcriber_started.wait(timeout=2.0)
    assert rig.manager.cancel_transcription() is True
    # The transcriber can start before the stopper has marked capture as finished.
    assert session_a.capture_finished.wait(timeout=2.0)
    assert _returns_within(lambda: TrayIndicator._external_start(fake))
    assert rig.manager._session is not session_a
    assert rig.manager.state is RecognitionState.LISTENING

    rig.release_transcriber.set()
    rig.join_all()
    assert rig.delivered == []


def test_tray_quit_waits_until_stop_returns(rig: _Rig) -> None:
    """Quit right after Stop shuts the injector down only after Stop and its IDLE callbacks."""
    TrayIndicator = _tray_class()
    rig.start(speech=False)
    session = rig.manager._session
    rig.block_idle = threading.Event()
    waiting = _watch_stop_complete_wait(session)
    fake = _tray(rig.manager)
    fake._suspend_handler = None
    TrayIndicator._external_stop(fake)
    assert rig.in_idle_callback.wait(timeout=2.0)

    with patch("vocalinux.ui.tray_indicator.Gtk"):
        quitter = threading.Thread(target=TrayIndicator._quit, args=(fake,))
        quitter.start()
        assert waiting.wait(timeout=2.0), "Quit did not wait for the requested stop"
        fake.text_injector.stop.assert_not_called()
        rig.block_idle.set()
        quitter.join(timeout=5.0)
    assert not quitter.is_alive()
    assert session.stop_complete.is_set()
    fake.text_injector.stop.assert_called_once_with()
    rig.join_all()
    # A non-daemon worker would keep the process alive after Quit until the text is done.
    assert [worker.daemon for worker in rig.stop_threads] == [True]


def test_tray_quit_before_the_stop_worker_runs_waits_for_it(rig: _Rig) -> None:
    """Quit sent before the stop worker has elected itself still waits for that Stop."""
    TrayIndicator = _tray_class()
    rig.hold_stop = True
    rig.start()
    session = rig.manager._session
    waiting = _watch_stop_complete_wait(session)
    fake = _tray(rig.manager)
    fake._suspend_handler = None
    TrayIndicator._external_stop(fake)
    assert rig.stop_entered.wait(timeout=2.0)
    assert session.stop_owner is None
    with patch("vocalinux.ui.tray_indicator.Gtk"):
        quitter = threading.Thread(target=TrayIndicator._quit, args=(fake,))
        quitter.start()
        assert waiting.wait(timeout=2.0), "Quit did not wait for the queued stop"
        fake.text_injector.stop.assert_not_called()
        rig.release_stop.set()
        assert rig.transcriber_started.wait(timeout=2.0)
        rig.release_transcriber.set()
        quitter.join(timeout=5.0)
    assert not quitter.is_alive()
    fake.text_injector.stop.assert_called_once_with()
    rig.join_all()
    assert rig.delivered == [TEXT]
    assert len(rig.stop_threads) == 1


def test_tray_quit_does_not_stop_a_session_started_after_the_one_it_waits_for(
    rig: _Rig,
) -> None:
    """Quit waits only for session A's stop; a session B started meanwhile keeps recording."""
    TrayIndicator = _tray_class()
    rig.start()
    session_a = rig.manager._session
    fake = _tray(rig.manager)
    fake._suspend_handler = None
    TrayIndicator._external_stop(fake)
    assert rig.transcriber_started.wait(timeout=2.0)

    stop_complete = session_a.stop_complete
    real_wait = stop_complete.wait

    def finish_a_and_start_b(timeout: Optional[float] = None) -> bool:
        # Between Quit's check and its wait, A ends and a shortcut starts B.
        rig.release_transcriber.set()
        assert real_wait(5.0)
        assert rig.manager.start_recognition() is True
        return real_wait(timeout)

    stop_complete.wait = finish_a_and_start_b  # type: ignore[method-assign]
    with patch("vocalinux.ui.tray_indicator.Gtk"):
        assert _returns_within(lambda: TrayIndicator._quit(fake), timeout=5.0)
    assert rig.manager._session is not session_a
    assert rig.manager.state is RecognitionState.LISTENING
    assert len(rig.stop_threads) == 1
    assert rig.delivered == [TEXT]


def test_tray_quit_waits_on_the_event_it_picked_not_a_later_session(
    rig: _Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """A ends and B starts after pending_stop_event() returned: Quit waits on A's event, not B's."""
    TrayIndicator = _tray_class()
    rig.start()
    session_a = rig.manager._session
    fake = _tray(rig.manager)
    fake._suspend_handler = None
    TrayIndicator._external_stop(fake)
    assert rig.transcriber_started.wait(timeout=2.0)
    real_pending_stop_event = rig.manager.pending_stop_event

    def pick_a_then_start_b() -> Optional[threading.Event]:
        event = real_pending_stop_event()
        assert event is session_a.stop_complete
        rig.release_transcriber.set()
        assert event.wait(5.0)
        assert rig.manager.start_recognition() is True
        return event

    with (
        patch.object(rig.manager, "pending_stop_event", pick_a_then_start_b),
        patch("vocalinux.ui.tray_indicator.Gtk"),
        patch("vocalinux.ui.tray_indicator._STOP_RETURN_WAIT_SECONDS", 0.5),
        caplog.at_level("WARNING"),
    ):
        TrayIndicator._quit(fake)
    assert "Stop did not finish in time" not in caplog.text
    assert rig.manager._session is not session_a
    assert rig.manager.state is RecognitionState.LISTENING
    assert rig.delivered == [TEXT]


def test_pending_stop_event_is_none_on_the_thread_running_the_stop(rig: _Rig) -> None:
    """An IDLE callback on the stopping thread gets None: Quit from there cannot wait on itself."""
    seen: list[tuple[Optional[threading.Event], threading.Thread]] = []

    def on_state(state: RecognitionState) -> None:
        if state is RecognitionState.IDLE:
            seen.append((rig.manager.pending_stop_event(), threading.current_thread()))

    rig.start()
    session = rig.manager._session
    rig.block_idle = threading.Event()
    rig.manager.register_state_callback(on_state)
    assert rig.manager.request_stop() is True
    assert rig.transcriber_started.wait(timeout=2.0)
    rig.release_transcriber.set()
    assert rig.in_idle_callback.wait(timeout=2.0)
    # Any other thread still gets this session's stop signal.
    assert rig.manager.pending_stop_event() is session.stop_complete
    rig.block_idle.set()
    rig.join_all()
    assert seen == [(None, rig.stop_threads[0])]


def test_pending_stop_event_does_not_wait_for_the_lifecycle_lock(rig: _Rig) -> None:
    """A start holding the lock while it reloads the model must not stall Quit."""
    rig.start()
    session = rig.manager._session
    assert rig.manager.request_stop() is True
    assert rig.transcriber_started.wait(timeout=2.0)
    locked, unlock = threading.Event(), threading.Event()

    def hold_lock() -> None:
        with rig.manager._lifecycle_lock:
            locked.set()
            unlock.wait(timeout=5.0)

    holder = threading.Thread(target=hold_lock, daemon=True)
    holder.start()
    assert locked.wait(timeout=2.0)
    seen: list[Optional[threading.Event]] = []
    try:
        assert _returns_within(lambda: seen.append(rig.manager.pending_stop_event()))
    finally:
        unlock.set()
        holder.join(timeout=2.0)
    assert seen == [session.stop_complete]
    rig.release_transcriber.set()
    rig.join_all()


def test_tray_quit_gives_up_waiting_for_a_stuck_stop(
    rig: _Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """A Stop that does not return in time is logged and Quit carries on shutting down."""
    TrayIndicator = _tray_class()
    rig.start()
    fake = _tray(rig.manager)
    fake._suspend_handler = None
    TrayIndicator._external_stop(fake)
    assert rig.transcriber_started.wait(timeout=2.0)
    with (
        patch("vocalinux.ui.tray_indicator.Gtk"),
        patch("vocalinux.ui.tray_indicator._STOP_RETURN_WAIT_SECONDS", 0.05),
        caplog.at_level("WARNING"),
    ):
        assert _returns_within(lambda: TrayIndicator._quit(fake))
    assert "Stop did not finish in time" in caplog.text
    fake.text_injector.stop.assert_called_once_with()
    assert not rig.manager._session.stop_complete.is_set()


def test_tray_quit_while_recording_still_does_not_stop(rig: _Rig) -> None:
    """Without a pending stop, Quit leaves the recording alone, as before this change."""
    TrayIndicator = _tray_class()
    rig.start()
    fake = _tray(rig.manager)
    fake._suspend_handler = None
    with patch("vocalinux.ui.tray_indicator.Gtk"):
        assert _returns_within(lambda: TrayIndicator._quit(fake))
    assert rig.manager.state is RecognitionState.LISTENING
    assert rig.stop_threads == []
    assert not rig.transcriber_started.is_set()
