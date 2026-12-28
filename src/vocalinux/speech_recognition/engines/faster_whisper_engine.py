"""Faster-Whisper speech recognition engine for Vocalinux.

This module wraps `faster_whisper.WhisperModel` behind the Engine Protocol. It
reuses the same audio preprocessing used by the OpenAI Whisper backend and is
designed to be significantly faster on CPU thanks to CTranslate2 and INT8
quantization.
"""

import logging
from typing import Iterable, Optional, Protocol

import numpy as np

from ...utils.faster_whisper_model_info import (
    FASTER_WHISPER_MODEL_INFO,
    _has_torch_cuda,
    get_compute_type,
    get_model_path,
    get_recommended_model,
)

logger = logging.getLogger(__name__)


class _Segment(Protocol):
    """Minimal Protocol for a faster-whisper transcription segment."""

    text: str


class _WhisperModel(Protocol):
    """Minimal Protocol for faster-whisper.WhisperModel API surface used here."""

    def transcribe(
        self,
        audio: np.ndarray,
        language: Optional[str],
        task: str,
        beam_size: int,
        best_of: int,
        condition_on_previous_text: bool,
        initial_prompt: Optional[str],
    ) -> tuple[Iterable[_Segment], object]:
        """Transcribe audio and return segments with metadata."""
        ...


class FasterWhisperEngine:
    """faster-whisper backend implementing the Engine Protocol."""

    def __init__(
        self,
        model_size: Optional[str] = None,
        device: Optional[str] = None,
        language: str = "auto",
    ) -> None:
        """Create a faster-whisper engine instance.

        Args:
            model_size: faster-whisper model name (e.g. "tiny"). Defaults to the
                recommended model for the current system.
            device: "cpu" or "cuda". Auto-detected when None.
            language: Language code ("auto" for auto-detect).
        """
        self.model_size = model_size or get_recommended_model()[0]
        self.language = language
        self._device = device
        self._model: Optional[_WhisperModel] = None
        self._model_initialized = False

    @property
    def device(self) -> str:
        """Return the compute device, detecting CUDA if not explicitly set."""
        if self._device is not None:
            return self._device
        return "cuda" if _has_torch_cuda() else "cpu"

    def init(self) -> None:
        """Load the faster-whisper model."""
        if self._model_initialized:
            return

        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            logger.error(f"Failed to import faster-whisper: {e}")
            raise

        if self.model_size not in FASTER_WHISPER_MODEL_INFO:
            logger.warning(
                f"Model size '{self.model_size}' not valid for faster-whisper. "
                f"Valid options: {list(FASTER_WHISPER_MODEL_INFO.keys())}. Using 'tiny'."
            )
            self.model_size = "tiny"

        device = self.device
        compute_type = get_compute_type(device)

        logger.info(
            f"Loading faster-whisper '{self.model_size}' model on {device} "
            f"with compute_type={compute_type}"
        )

        # Load the checksum-gated snapshot from models_dir. local_files_only
        # keeps faster-whisper from fetching an unpinned Hugging Face revision.
        model_dir = get_model_path(self.model_size)
        self._model = WhisperModel(
            model_dir,
            device=device,
            compute_type=compute_type,
            local_files_only=True,
        )
        self._model_initialized = True
        logger.info("faster-whisper engine initialized successfully.")

    def is_ready(self) -> bool:
        """Return True if the model has been loaded successfully."""
        return self._model_initialized and self._model is not None

    def cleanup(self) -> None:
        """Release the loaded model."""
        self._model = None
        self._model_initialized = False

    def _normalize_language(self, language: Optional[str] = None) -> Optional[str]:
        """Map Vocalinux language codes to faster-whisper language codes."""
        language = self.language if language is None else language
        if language == "auto":
            return None
        if language == "en-us" or language == "en-in":
            return "en"
        return language

    def transcribe(
        self,
        audio_buffer: list[bytes],
        language: Optional[str] = None,
        initial_prompt: Optional[str] = None,
    ) -> str:
        """Transcribe the provided audio buffer.

        Args:
            audio_buffer: List of audio data chunks (16-bit PCM at 16kHz).
            language: Per-call override of the configured engine language
                (#805): a one-shot dictation binds its session language here
                so a later restore cannot rewrite it mid-flight. None uses
                ``self.language``.
            initial_prompt: Optional vocabulary prompt used to bias recognition.

        Returns:
            Recognized text.
        """
        if not self.is_ready():
            logger.warning("faster-whisper engine is not initialized")
            return ""

        model = self._model
        if model is None or not audio_buffer:
            return ""

        try:
            audio_data = np.frombuffer(b"".join(audio_buffer), dtype=np.int16)
            audio_float = audio_data.astype(np.float32) / 32768.0

            segments, _info = model.transcribe(
                audio_float,
                language=self._normalize_language(language),
                task="transcribe",
                beam_size=5,
                best_of=5,
                condition_on_previous_text=False,
                initial_prompt=initial_prompt,
            )

            text_parts = [segment.text.strip() for segment in segments if segment.text]
            text = " ".join(text_parts).strip()

            if text:
                logger.info("faster-whisper transcribed %d chars", len(text))
                logger.debug("faster-whisper transcript: %r", text)
            else:
                logger.debug("faster-whisper returned empty transcription")

            return text

        except (RuntimeError, OSError, ValueError) as e:
            logger.error(f"Error in faster-whisper transcription: {e}", exc_info=True)
            return ""
