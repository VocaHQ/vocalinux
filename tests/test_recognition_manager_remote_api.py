"""
Test coverage for remote API speech recognition engine.

These tests cover the remote API engine added in PR #335.
"""

import sys
import unittest
from collections.abc import Iterator, Sequence
from types import ModuleType
from typing import Any
from unittest.mock import ANY, MagicMock, Mock

import pytest


def _load_real_requests() -> ModuleType:
    """Import the genuine ``requests`` package, whatever ``sys.modules`` holds.

    Other test modules install a ``MagicMock`` as ``requests`` at collection
    time, so a plain import here can return a mock. Import afresh with the
    cached entries set aside, then put them back untouched.
    """
    import importlib

    def is_requests(name: str) -> bool:
        return name == "requests" or name.startswith("requests.")

    saved = {name: module for name, module in sys.modules.items() if is_requests(name)}
    for name in saved:
        del sys.modules[name]
    try:
        return importlib.import_module("requests")
    finally:
        for name in [name for name in sys.modules if is_requests(name)]:
            del sys.modules[name]
        sys.modules.update(saved)


real_requests = _load_real_requests()


# autouse fixture: inject mock modules before each test, restore sys.modules after test,
# prevent polluting other test files in the same pytest session.
@pytest.fixture(autouse=True)
def _mock_heavy_deps(monkeypatch):
    """Mock heavy dependencies via sys.modules, restoring after each test."""
    for mod in [
        "vosk",
        "whisper",
        "pyaudio",
        "wave",
        "tqdm",
        "numpy",
        "torch",
        "psutil",
    ]:
        monkeypatch.setitem(sys.modules, mod, MagicMock())

    # pywhispercpp requires submodule structure
    mock_pywhispercpp = MagicMock()
    mock_pywhispercpp.model = MagicMock()
    mock_pywhispercpp.model.Model = MagicMock()
    monkeypatch.setitem(sys.modules, "pywhispercpp", mock_pywhispercpp)
    monkeypatch.setitem(sys.modules, "pywhispercpp.model", mock_pywhispercpp.model)

    # requests keeps its real exception hierarchy so the failure classification
    # (ConnectTimeout is both a ConnectionError and a Timeout, JSONDecodeError
    # is a ValueError) behaves exactly as it does against a real server.
    mock_requests = MagicMock()
    mock_requests.exceptions = real_requests.exceptions
    monkeypatch.setitem(sys.modules, "requests", mock_requests)

    yield


def _import_manager():
    """Delayed import of SpeechRecognitionManager to ensure fixture mocks take effect before execution."""
    from vocalinux.speech_recognition.recognition_manager import SpeechRecognitionManager

    return SpeechRecognitionManager


def _get_mock_requests():
    """Get the mock requests object currently injected into sys.modules."""
    return sys.modules["requests"]


def _get_mock_session():
    """Get the mock session instance returned by requests.Session()."""
    return _get_mock_requests().Session.return_value


def _setup_requests_get_ok(status_code=200):
    """Configure mock session.get to return a successful response."""
    mock_session = _get_mock_session()
    mock_response = Mock()
    mock_response.ok = True
    mock_response.status_code = status_code
    mock_session.get.return_value = mock_response
    return mock_session.get


def _setup_requests_get_error(exception):
    """Configure mock session.get to throw an exception."""
    mock_session = _get_mock_session()
    mock_session.get.side_effect = exception
    return mock_session.get


def _setup_requests_get_non_ok(status_code=500):
    """Configure mock session.get to return a non-successful response."""
    mock_session = _get_mock_session()
    mock_response = Mock()
    mock_response.ok = False
    mock_response.status_code = status_code
    mock_session.get.return_value = mock_response
    return mock_session.get


def _setup_requests_post_ok(json_data, status_code=200):
    """Configure mock session.post to return a successful response."""
    mock_session = _get_mock_session()
    mock_response = Mock()
    mock_response.status_code = status_code
    mock_response.json.return_value = json_data
    mock_session.post.return_value = mock_response
    return mock_session.post


def _setup_requests_post_error(exception):
    """Configure mock session.post to throw an exception."""
    mock_session = _get_mock_session()
    mock_session.post.side_effect = exception
    return mock_session.post


def _setup_requests_post_status(status_code, raise_for_status_error=None):
    """Configure mock session.post to return a response with a specific status code."""
    mock_session = _get_mock_session()
    mock_response = Mock()
    mock_response.status_code = status_code
    if raise_for_status_error:
        mock_response.raise_for_status.side_effect = raise_for_status_error
    mock_session.post.return_value = mock_response
    return mock_session.post


def _http_error(status_code: int, reason: str, body: str = "") -> Exception:
    """Build the HTTPError a real ``Response.raise_for_status()`` raises."""
    response = Mock()
    response.status_code = status_code
    response.reason = reason
    response.text = body
    return real_requests.exceptions.HTTPError(
        f"{status_code} Client Error: {reason}", response=response
    )


class TestRemoteAPIEngine(unittest.TestCase):
    """Test cases for remote API speech recognition engine."""

    def test_remote_api_init_without_url(self):
        """Test remote API initialization without URL."""
        SpeechRecognitionManager = _import_manager()
        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="",
        )
        # Should not raise, just set _model_initialized to False
        self.assertFalse(manager._model_initialized)

    def test_remote_api_init_with_invalid_url(self):
        """Test remote API initialization with invalid URL format."""
        SpeechRecognitionManager = _import_manager()
        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="invalid-url",
        )
        # Should not raise, just set _model_initialized to False
        self.assertFalse(manager._model_initialized)

    def test_remote_api_init_with_valid_url(self):
        """Test remote API initialization with valid HTTP URL."""
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
        )
        # Should set _model_initialized to True
        self.assertTrue(manager._model_initialized)

    def test_remote_api_init_with_valid_https_url(self):
        """Test remote API initialization with HTTPS URL."""
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="https://192.168.1.100:9090",
        )
        self.assertTrue(manager._model_initialized)

    def test_remote_api_init_strips_trailing_slash(self):
        """Test remote API initialization strips trailing slash from URL."""
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090/",
        )
        # URL should have trailing slash stripped
        self.assertFalse(manager.remote_api_url.endswith("/"))

    def test_remote_api_init_with_connection_failure(self):
        """Test remote API initialization handles connection failure gracefully."""
        SpeechRecognitionManager = _import_manager()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
        )
        # Should still set _model_initialized to True (will retry later)
        self.assertTrue(manager._model_initialized)

    def test_remote_api_init_with_server_error(self):
        """Test remote API initialization handles non-OK server response."""
        SpeechRecognitionManager = _import_manager()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
        )
        # Should still set _model_initialized to True (warns but continues)
        self.assertTrue(manager._model_initialized)

    def test_remote_api_init_with_api_key(self):
        """Test remote API initialization includes API key in headers."""
        SpeechRecognitionManager = _import_manager()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
            remote_api_key="test-api-key",
        )
        self.assertTrue(manager._model_initialized)
        self.assertEqual(manager.remote_api_key, "test-api-key")

    def test_remote_api_init_with_inference_endpoint(self):
        """Test remote API initialization with whisper.cpp server endpoint."""
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
            remote_api_endpoint="/inference",
        )
        self.assertEqual(manager.remote_api_endpoint, "/inference")

    def test_remote_api_init_with_openai_endpoint(self):
        """Test remote API initialization with OpenAI compatible endpoint."""
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:8080",
            remote_api_endpoint="/v1/audio/transcriptions",
        )
        self.assertEqual(manager.remote_api_endpoint, "/v1/audio/transcriptions")

    def test_remote_api_init_with_model_name(self):
        """Test remote API initialization stores a configurable model name."""
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:8000",
            remote_api_endpoint="/v1/audio/transcriptions",
            remote_api_model="sensevoice",
        )
        self.assertEqual(manager.remote_api_model, "sensevoice")

    def test_model_ready_remote_api_initialized(self):
        """Test model_ready returns True for remote API when initialized."""
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
        )
        # Should be available after initialization
        self.assertTrue(manager.model_ready)

    def test_model_ready_remote_api_not_initialized(self):
        """Test model_ready returns False when remote API not initialized."""
        SpeechRecognitionManager = _import_manager()
        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="",
        )
        # Should not be available without URL
        self.assertFalse(manager.model_ready)


class TestRemoteAPITranscription(unittest.TestCase):
    """Test cases for remote API transcription functionality."""

    def setUp(self):
        """Set up test fixtures."""
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        self.manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
            remote_api_key="test-key",
            remote_api_endpoint="/inference",
        )

    def test_transcribe_with_empty_buffer(self):
        """Test transcription with empty audio buffer."""
        result = self.manager._transcribe_with_remote_api([], None)
        self.assertEqual(result, "")

    def test_transcribe_with_no_url(self):
        """Test transcription when URL is not set."""
        self.manager.remote_api_url = ""
        result = self.manager._transcribe_with_remote_api([b"test"], None)
        self.assertEqual(result, "")

    def test_transcribe_with_openai_endpoint_success(self):
        """Test successful transcription via OpenAI endpoint."""
        from unittest.mock import patch

        with patch.object(self.manager, "_try_openai_api") as mock_openai:
            mock_openai.return_value = "test transcription"

            # Change endpoint to OpenAI
            self.manager.remote_api_endpoint = "/v1/audio/transcriptions"
            result = self.manager._transcribe_with_remote_api(
                [b"test-audio-data"], self.manager._http_session
            )

            self.assertEqual(result, "test transcription")

    def test_transcribe_with_whisper_cpp_server_endpoint_success(self):
        """Test successful transcription via whisper.cpp server endpoint."""
        from unittest.mock import patch

        with patch.object(self.manager, "_try_whispercpp_server_api") as mock_server:
            mock_server.return_value = "hello world"

            result = self.manager._transcribe_with_remote_api(
                [b"audio-bytes"], self.manager._http_session
            )

            self.assertEqual(result, "hello world")

    def test_transcribe_with_whispercpp_api_failing(self):
        """Test transcription returns empty string when whisper.cpp server API fails."""
        from unittest.mock import patch

        with patch.object(self.manager, "_try_whispercpp_server_api") as mock_server:
            mock_server.return_value = None

            result = self.manager._transcribe_with_remote_api(
                [b"some-audio"], self.manager._http_session
            )

            # Should return empty string when API returns None
            self.assertEqual(result, "")
            mock_server.assert_called_once()

    def test_transcribe_with_openai_api_failing(self):
        """Test transcription returns empty string when OpenAI API fails."""
        from unittest.mock import patch

        self.manager.remote_api_endpoint = "/v1/audio/transcriptions"
        with patch.object(self.manager, "_try_openai_api") as mock_openai:
            mock_openai.return_value = None

            result = self.manager._transcribe_with_remote_api(
                [b"some-audio"], self.manager._http_session
            )

            # Should return empty string when API returns None
            self.assertEqual(result, "")
            mock_openai.assert_called_once()

    def test_transcribe_with_language_en_us_conversion(self):
        """Test language code conversion from en-us to en."""
        from unittest.mock import patch

        with patch.object(self.manager, "_try_whispercpp_server_api") as mock_server:
            mock_server.return_value = "test"

            self.manager.language = "en-us"
            self.manager._transcribe_with_remote_api([b"audio"], self.manager._http_session)

            # Should have been called with "en" (converted from "en-us")
            mock_server.assert_called_once_with(ANY, "en", ANY, ANY)

    def test_transcribe_with_language_en_in_conversion(self):
        """English (India) catalog id must map to Whisper code 'en'."""
        from unittest.mock import patch

        with patch.object(self.manager, "_try_whispercpp_server_api") as mock_server:
            mock_server.return_value = "test"

            self.manager.language = "en-in"
            self.manager._transcribe_with_remote_api([b"audio"], self.manager._http_session)

            mock_server.assert_called_once_with(ANY, "en", ANY, ANY)

    def test_transcribe_with_language_auto(self):
        """Test with auto language detection."""
        from unittest.mock import patch

        with patch.object(self.manager, "_try_whispercpp_server_api") as mock_server:
            mock_server.return_value = "test"

            self.manager.language = "auto"
            self.manager._transcribe_with_remote_api([b"audio"], self.manager._http_session)

            # Should pass None for auto detection
            mock_server.assert_called_once_with(ANY, None, ANY, ANY)

    def test_transcribe_unexpected_exception_returns_empty(self):
        """An unexpected exception inside transcription is caught and returns ''."""
        from unittest.mock import patch

        with patch.object(self.manager, "_try_whispercpp_server_api") as mock_server:
            mock_server.side_effect = RuntimeError("boom")

            result = self.manager._transcribe_with_remote_api(
                [b"audio"], self.manager._http_session
            )

            self.assertEqual(result, "")


class TestOpenAIAPIFormat(unittest.TestCase):
    """Test cases for OpenAI compatible API format."""

    def setUp(self):
        """Set up test fixtures."""
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        self.manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:8080",
            remote_api_key="my-api-key",
            remote_api_endpoint="/v1/audio/transcriptions",
        )

    def test_try_openai_api_success(self):
        """Test successful transcription via OpenAI API format."""
        _setup_requests_post_ok({"text": "transcribed text"})

        result = self.manager._try_openai_api(
            b"wav-bytes", "en", {"Authorization": "Bearer key"}, self.manager._http_session
        )

        self.assertEqual(result, "transcribed text")

    def test_try_openai_api_with_404(self):
        """Test OpenAI API format returns None for 404."""
        _setup_requests_post_status(404, _http_error(404, "Not Found"))

        result = self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        self.assertIsNone(result)

    def test_try_openai_api_connection_error(self):
        """Test OpenAI API handles connection errors gracefully."""
        _setup_requests_post_error(Exception("Connection refused"))

        result = self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        self.assertIsNone(result)

    def test_try_openai_api_with_language(self):
        """Test OpenAI API includes language in request."""
        mock_post = _setup_requests_post_ok({"text": "result"})

        self.manager._try_openai_api(b"wav-bytes", "fr", {}, self.manager._http_session)

        # Check that language was included in the data
        mock_post.assert_called_once()
        call_kwargs = mock_post.call_args[1]
        self.assertEqual(call_kwargs["data"]["language"], "fr")

    def test_try_openai_api_uses_configured_model(self):
        """Test OpenAI API sends the configured model name."""
        mock_post = _setup_requests_post_ok({"text": "result"})
        self.manager.remote_api_model = "custom-asr-model"

        self.manager._try_openai_api(b"wav-bytes", "en", {}, self.manager._http_session)

        call_kwargs = mock_post.call_args[1]
        self.assertEqual(call_kwargs["data"]["model"], "custom-asr-model")

    def test_try_openai_api_accepts_funasr_metadata_response(self):
        """Test OpenAI-compatible FunASR/SenseVoice responses with metadata."""
        _setup_requests_post_ok(
            {
                "text": "hello from sensevoice",
                "language": "en",
                "emotion": "neutral",
                "duration": 1.2,
            }
        )

        result = self.manager._try_openai_api(b"wav-bytes", "en", {}, self.manager._http_session)

        self.assertEqual(result, "hello from sensevoice")

    def test_try_openai_api_strips_sensevoice_inline_labels(self):
        """Test SenseVoice rich-text labels are not injected into the desktop."""
        _setup_requests_post_ok({"text": "<|en|><|NEUTRAL|><|Speech|><|withitn|>hello"})

        result = self.manager._try_openai_api(b"wav-bytes", "en", {}, self.manager._http_session)

        self.assertEqual(result, "hello")

    def test_try_openai_api_accepts_segmented_response(self):
        """Test OpenAI-compatible responses that include transcript segments."""
        _setup_requests_post_ok(
            {
                "segments": [
                    {"text": "first part"},
                    {"text": "second part"},
                ],
                "metadata": {"model": "sensevoice"},
            }
        )

        result = self.manager._try_openai_api(b"wav-bytes", "en", {}, self.manager._http_session)

        self.assertEqual(result, "first part\nsecond part")

    def test_try_openai_api_server_error(self):
        """Test OpenAI API handles 500 server error via raise_for_status."""
        _setup_requests_post_status(500, Exception("500 Server Error"))

        result = self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        self.assertIsNone(result)

    def test_try_openai_api_auth_error(self):
        """Test OpenAI API handles 401 unauthorized via raise_for_status."""
        _setup_requests_post_status(401, Exception("401 Unauthorized"))

        result = self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        self.assertIsNone(result)


class TestRemoteAPIDictionaryBias(unittest.TestCase):
    """Custom dictionary terms sent to OpenAI-compatible remote APIs (#1046)."""

    def setUp(self):
        """Set up a manager with a stub dictionary manager."""
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()
        self.dictionary = Mock()
        self.dictionary.build_bias_terms.return_value = ["Northwind", "Alder Creek Design"]
        self.dictionary.build_initial_prompt.return_value = "Northwind Alder Creek Design"
        self.manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:8080",
            remote_api_endpoint="/v1/audio/transcriptions",
            dictionary_manager=self.dictionary,
        )

    def _post_data(self, mock_post, call_index=0):
        """Return the multipart data of one recorded POST."""
        return mock_post.call_args_list[call_index][1]["data"]

    def test_auto_mode_sends_prompt_for_generic_servers(self):
        """auto resolves to prompt for non-Mistral hosts."""
        mock_post = _setup_requests_post_ok({"text": "ok"})

        self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        data = self._post_data(mock_post)
        self.assertEqual(data["prompt"], "Northwind Alder Creek Design")
        self.assertNotIn("context_bias", data)
        self.assertEqual(data["model"], "whisper-1")
        self.assertEqual(data["language"], "en")

    def test_auto_mode_sends_context_bias_for_mistral(self):
        """auto resolves to one context_bias field per term on api.mistral.ai."""
        mock_post = _setup_requests_post_ok({"text": "ok"})
        self.manager.remote_api_url = "https://api.mistral.ai"

        self.manager._try_openai_api(b"wav", "de", {}, self.manager._http_session)

        data = self._post_data(mock_post)
        self.assertEqual(data["context_bias"], ["Northwind", "Alder Creek Design"])
        self.assertNotIn("prompt", data)

    def test_auto_mode_does_not_match_lookalike_hosts(self):
        """Only mistral.ai and its subdomains select context_bias."""
        for url in ("https://notmistral.ai", "https://mistral.ai.example.com"):
            self.manager.remote_api_url = url
            self.assertEqual(self.manager._resolve_remote_api_bias_mode(), "prompt")
        for url in (
            "https://mistral.ai",
            "https://mistral.ai.",
            "https://api.mistral.ai.",
            "  https://API.MISTRAL.AI:443  ",
        ):
            self.manager.remote_api_url = url
            self.assertEqual(self.manager._resolve_remote_api_bias_mode(), "context_bias")

    def test_auto_mode_falls_back_to_prompt_on_malformed_url(self):
        """Unparseable server URLs safely fall back to prompt mode."""
        self.manager.remote_api_url = "http://[::1"
        self.assertEqual(self.manager._resolve_remote_api_bias_mode(), "prompt")

    def test_explicit_context_bias_mode(self):
        """context_bias mode is honoured for any host."""
        mock_post = _setup_requests_post_ok({"text": "ok"})
        self.manager.reconfigure(remote_api_bias_mode="context_bias")

        self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        self.assertEqual(
            self._post_data(mock_post)["context_bias"], ["Northwind", "Alder Creek Design"]
        )

    def test_context_bias_multipart_wire_format_repeats_field_per_term(self):
        """requests serializes context_bias as repeated plain form-data fields."""
        mock_post = _setup_requests_post_ok({"text": "ok"})
        self.manager.remote_api_url = "https://api.mistral.ai"

        self.manager._try_openai_api(b"RIFFDATA", "de", {}, self.manager._http_session)

        call_kwargs = mock_post.call_args[1]
        saved = {
            name: mod
            for name, mod in list(sys.modules.items())
            if name == "requests" or name.startswith("requests.")
        }
        try:
            for name in saved:
                sys.modules.pop(name, None)
            import requests as real_requests

            prepared = real_requests.Request(
                "POST",
                "https://api.mistral.ai/v1/audio/transcriptions",
                files=call_kwargs["files"],
                data=call_kwargs["data"],
            ).prepare()
        finally:
            for name in list(sys.modules):
                if name == "requests" or name.startswith("requests."):
                    sys.modules.pop(name, None)
            sys.modules.update(saved)

        body = prepared.body.decode("utf-8") if isinstance(prepared.body, bytes) else prepared.body
        self.assertIn('name="context_bias"\r\n\r\nNorthwind\r\n', body)
        self.assertIn('name="context_bias"\r\n\r\nAlder Creek Design\r\n', body)
        self.assertNotIn("context_bias[]", body)

    def test_explicit_prompt_mode_on_mistral(self):
        """prompt mode overrides the Mistral auto-detection."""
        mock_post = _setup_requests_post_ok({"text": "ok"})
        self.manager.remote_api_url = "https://api.mistral.ai"
        self.manager.remote_api_bias_mode = "prompt"

        self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        data = self._post_data(mock_post)
        self.assertEqual(data["prompt"], "Northwind Alder Creek Design")
        self.assertNotIn("context_bias", data)

    def test_off_mode_sends_no_terms(self):
        """off leaves the request unchanged."""
        mock_post = _setup_requests_post_ok({"text": "ok"})
        self.manager.remote_api_bias_mode = "off"

        self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        self.assertEqual(self._post_data(mock_post), {"model": "whisper-1", "language": "en"})
        self.dictionary.build_bias_terms.assert_not_called()
        self.dictionary.build_initial_prompt.assert_not_called()

    def test_disabled_or_empty_dictionary_leaves_request_unchanged(self):
        """With no terms, the payload matches the request sent before #1046."""
        mock_post = _setup_requests_post_ok({"text": "ok"})
        self.dictionary.build_initial_prompt.return_value = None
        self.dictionary.build_bias_terms.return_value = []

        self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)
        self.manager.remote_api_url = "https://api.mistral.ai"
        self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        for index in (0, 1):
            self.assertEqual(
                self._post_data(mock_post, index), {"model": "whisper-1", "language": "en"}
            )

    def test_terms_are_read_for_every_request(self):
        """Edits to the terms file apply to the next request."""
        mock_post = _setup_requests_post_ok({"text": "ok"})

        self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)
        self.dictionary.build_initial_prompt.return_value = "Kubernetes"
        self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        self.assertEqual(self._post_data(mock_post, 1)["prompt"], "Kubernetes")

    def test_rejected_bias_is_retried_once_without_terms(self):
        """HTTP 400, 413, and 422 on a request carrying terms retry once without them."""
        for status_code, url, expected_field in (
            (400, "https://api.mistral.ai", "context_bias"),
            (413, "http://localhost:8080", "prompt"),
            (422, "http://localhost:8080", "prompt"),
        ):
            with self.subTest(status_code=status_code, field=expected_field):
                self.manager.remote_api_url = url
                mock_session = _get_mock_session()
                mock_session.post.reset_mock()
                rejected = Mock(status_code=status_code)
                accepted = Mock(status_code=200)
                accepted.json.return_value = {"text": "still works"}
                mock_session.post.side_effect = [rejected, accepted]

                with self.assertLogs(
                    "vocalinux.speech_recognition.recognition_manager", level="WARNING"
                ) as logs:
                    result = self.manager._try_openai_api(
                        b"wav", "en", {}, self.manager._http_session
                    )

                self.assertEqual(result, "still works")
                self.assertEqual(mock_session.post.call_count, 2)
                self.assertIn(expected_field, self._post_data(mock_session.post, 0))
                self.assertEqual(
                    self._post_data(mock_session.post, 1),
                    {"model": "whisper-1", "language": "en"},
                )
                self.assertTrue(
                    any(
                        expected_field in line and "retrying without them" in line
                        for line in logs.output
                    )
                )

    def test_failed_retry_after_rejected_bias_stops_after_one_retry(self):
        """If the retry without terms also fails, no further retries occur."""
        mock_session = _get_mock_session()
        first = Mock(status_code=400)
        second = Mock(status_code=400)
        second.raise_for_status.side_effect = Exception("400 Bad Request")
        mock_session.post.side_effect = [first, second]

        result = self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        self.assertIsNone(result)
        self.assertEqual(mock_session.post.call_count, 2)

    def test_not_found_with_terms_is_not_retried(self):
        """HTTP 404 is not treated as a rejected-bias error."""
        mock_session = _get_mock_session()
        not_found = Mock(status_code=404)
        not_found.raise_for_status.side_effect = _http_error(404, "Not Found")
        mock_session.post.return_value = not_found

        result = self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        self.assertIsNone(result)
        mock_session.post.assert_called_once()

    def test_rejection_without_terms_is_not_retried(self):
        """Requests without terms keep the previous single-attempt behaviour."""
        self.dictionary.build_initial_prompt.return_value = None
        mock_post = _setup_requests_post_status(400, Exception("400 Bad Request"))

        result = self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        self.assertIsNone(result)
        mock_post.assert_called_once()

    def test_server_error_with_terms_is_not_retried(self):
        """Only client errors that can stem from the terms trigger a retry."""
        mock_post = _setup_requests_post_status(500, Exception("500 Server Error"))

        result = self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        self.assertIsNone(result)
        mock_post.assert_called_once()

    def test_dictionary_errors_do_not_break_dictation(self):
        """A failing terms read sends the request without terms in either mode."""
        mock_post = _setup_requests_post_ok({"text": "ok"})
        self.dictionary.build_initial_prompt.side_effect = OSError("unreadable")

        result = self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        self.assertEqual(result, "ok")
        self.assertNotIn("prompt", self._post_data(mock_post))

        mock_post = _setup_requests_post_ok({"text": "ok-mistral"})
        self.manager.remote_api_url = "https://api.mistral.ai"
        self.dictionary.build_bias_terms.side_effect = OSError("unreadable")

        result = self.manager._try_openai_api(b"wav", "en", {}, self.manager._http_session)

        self.assertEqual(result, "ok-mistral")
        self.assertNotIn("context_bias", self._post_data(mock_post))

    def test_api_key_is_never_logged_with_terms(self):
        """Debug logging of the bias fields never includes the API key."""
        _setup_requests_post_ok({"text": "ok"})
        self.manager.remote_api_key = "sk-secret-value"
        headers = {"Authorization": "Bearer sk-secret-value"}

        with self.assertLogs(
            "vocalinux.speech_recognition.recognition_manager", level="DEBUG"
        ) as logs:
            self.manager._try_openai_api(b"wav", "en", headers, self.manager._http_session)

        joined = "\n".join(logs.output)
        self.assertIn("Northwind", joined)
        self.assertNotIn("sk-secret-value", joined)

    def test_unknown_bias_mode_falls_back_to_auto(self):
        """Invalid configured modes are normalised to auto; empty/None normalize silently."""
        self.manager.reconfigure(remote_api_bias_mode="sometimes")
        self.assertEqual(self.manager.remote_api_bias_mode, "auto")
        self.manager.reconfigure(remote_api_bias_mode=123)
        self.assertEqual(self.manager.remote_api_bias_mode, "auto")
        self.manager.reconfigure(remote_api_bias_mode=None)
        self.assertEqual(self.manager.remote_api_bias_mode, "auto")
        self.manager.reconfigure(remote_api_bias_mode="")
        self.assertEqual(self.manager.remote_api_bias_mode, "auto")
        self.manager.reconfigure(remote_api_bias_mode=" Context_Bias ")
        self.assertEqual(self.manager.remote_api_bias_mode, "context_bias")

    def test_whispercpp_inference_endpoint_sends_no_terms(self):
        """The whisper.cpp /inference format is unchanged."""
        mock_post = _setup_requests_post_ok({"text": "ok"})

        self.manager._try_whispercpp_server_api(b"wav", "en", {}, self.manager._http_session)

        data = self._post_data(mock_post)
        self.assertNotIn("prompt", data)
        self.assertNotIn("context_bias", data)


class TestWhisperCppServerAPIFormat(unittest.TestCase):
    """Test cases for whisper.cpp server API format."""

    def setUp(self):
        """Set up test fixtures."""
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        self.manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
            remote_api_key="server-key",
            remote_api_endpoint="/inference",
        )

    def test_try_whispercpp_server_api_success(self):
        """Test successful transcription via whisper.cpp server API."""
        _setup_requests_post_ok({"text": "spoken words"})

        result = self.manager._try_whispercpp_server_api(
            b"audio-wav", "de", {"Authorization": "Bearer key"}, self.manager._http_session
        )

        self.assertEqual(result, "spoken words")

    def test_try_whispercpp_server_api_404(self):
        """Test whisper.cpp server returns None for 404."""
        _setup_requests_post_status(404, _http_error(404, "Not Found"))

        result = self.manager._try_whispercpp_server_api(
            b"wav", "es", {}, self.manager._http_session
        )

        self.assertIsNone(result)

    def test_try_whispercpp_server_api_connection_error(self):
        """Test whisper.cpp server handles connection errors."""
        _setup_requests_post_error(Exception("Connection refused"))

        result = self.manager._try_whispercpp_server_api(
            b"wav", "es", {}, self.manager._http_session
        )

        self.assertIsNone(result)

    def test_try_whispercpp_server_api_server_error(self):
        """Test whisper.cpp server handles 500 error via raise_for_status."""
        _setup_requests_post_status(500, Exception("500 Server Error"))

        result = self.manager._try_whispercpp_server_api(
            b"wav", "en", {}, self.manager._http_session
        )

        self.assertIsNone(result)

    def test_try_whispercpp_server_api_auth_error(self):
        """Test whisper.cpp server handles 401 unauthorized via raise_for_status."""
        _setup_requests_post_status(401, Exception("401 Unauthorized"))

        result = self.manager._try_whispercpp_server_api(
            b"wav", "en", {}, self.manager._http_session
        )

        self.assertIsNone(result)


class TestRemoteAPIReconfiguration(unittest.TestCase):
    """Test cases for remote API settings updates."""

    def setUp(self):
        """Set up test fixtures."""
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        self.manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
        )

    def test_update_remote_api_url(self):
        """Test updating remote API URL via reconfigure triggers reinit."""
        _setup_requests_get_ok()

        self.manager.reconfigure(remote_api_url="https://new-server:9090")

        self.assertEqual(self.manager.remote_api_url, "https://new-server:9090")
        # Verify successful reinitialization after reconfigure
        self.assertTrue(self.manager._model_initialized)
        self.assertTrue(self.manager.model_ready)

    def test_update_remote_api_key(self):
        """Test updating remote API key via reconfigure."""
        self.manager.reconfigure(remote_api_key="new-secret-key")
        self.assertEqual(self.manager.remote_api_key, "new-secret-key")

    def test_update_remote_api_endpoint(self):
        """Test updating remote API endpoint via reconfigure."""
        self.manager.reconfigure(remote_api_endpoint="/v1/audio/transcriptions")
        self.assertEqual(self.manager.remote_api_endpoint, "/v1/audio/transcriptions")

    def test_update_remote_api_model(self):
        """Test updating remote API model via reconfigure."""
        self.manager.reconfigure(remote_api_model="sensevoice")
        self.assertEqual(self.manager.remote_api_model, "sensevoice")


class TestRemoteAPIReinitializeAfterResume(unittest.TestCase):
    """Test cases for reinitialize_after_resume with remote_api engine."""

    def test_reinitialize_after_resume_calls_init_remote_api(self):
        """Test that reinitialize_after_resume dispatches to _init_remote_api."""
        from unittest.mock import patch

        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
        )

        with patch.object(manager, "_init_remote_api") as mock_init:
            manager.reinitialize_after_resume()

        mock_init.assert_called_once()

    def test_reinitialize_after_resume_without_url_does_not_raise(self):
        """Test that reinitialize_after_resume with empty URL sets _model_initialized False."""
        SpeechRecognitionManager = _import_manager()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="",
        )

        # Should not raise any exception
        manager.reinitialize_after_resume()

        self.assertFalse(manager._model_initialized)

    def test_reinitialize_after_resume_unknown_engine_returns_silently(self):
        """Unknown engine value short-circuits reinit without raising or dispatching."""
        from unittest.mock import patch

        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
        )
        manager.engine = "bogus_engine"

        with (
            patch.object(manager, "_init_remote_api") as mock_remote,
            patch.object(manager, "_init_vosk") as mock_vosk,
            patch.object(manager, "_init_whisper") as mock_whisper,
            patch.object(manager, "_init_whispercpp") as mock_whispercpp,
        ):
            manager.reinitialize_after_resume()

        mock_remote.assert_not_called()
        mock_vosk.assert_not_called()
        mock_whisper.assert_not_called()
        mock_whispercpp.assert_not_called()
        self.assertFalse(manager._model_initialized)


class TestHTTPSession(unittest.TestCase):
    """Test cases for manager-owned requests.Session (connection pooling)."""

    def test_init_remote_api_creates_session(self):
        """_init_remote_api creates a requests.Session and stores it on _http_session."""
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
        )

        mock_requests = _get_mock_requests()
        mock_requests.Session.assert_called()
        self.assertIs(manager._http_session, mock_requests.Session.return_value)

    def test_transcribe_uses_session_post(self):
        """_try_whispercpp_server_api calls self._http_session.post, not module-level requests.post."""
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
            remote_api_endpoint="/inference",
        )

        mock_session = _get_mock_session()
        mock_response = Mock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"text": "hello"}
        mock_session.post.return_value = mock_response

        result = manager._try_whispercpp_server_api(b"wav-bytes", "en", {}, manager._http_session)

        self.assertEqual(result, "hello")
        mock_session.post.assert_called_once()
        # Module-level requests.post must NOT have been called
        self.assertFalse(_get_mock_requests().post.called)

    def test_reconfigure_away_from_remote_api_closes_session(self):
        """reconfigure(engine='vosk') from remote_api calls session.close() and nulls _http_session."""
        from unittest.mock import patch

        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
        )

        session = manager._http_session

        with patch.object(manager, "_init_vosk"):
            manager.reconfigure(engine="vosk", force_download=False)

        session.close.assert_called_once()
        self.assertIsNone(manager._http_session)

    def test_reinit_closes_previous_session_before_creating_new(self):
        """A second _init_remote_api call closes the previous session before creating a new one."""
        from unittest.mock import MagicMock

        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        # Give Session() distinct return values for each call so we can track them
        mock_requests = _get_mock_requests()
        first_session = MagicMock(name="session1")
        second_session = MagicMock(name="session2")
        first_session.get.return_value = Mock(ok=True, status_code=200)
        second_session.get.return_value = Mock(ok=True, status_code=200)
        mock_requests.Session.side_effect = [first_session, second_session]

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
        )

        self.assertIs(manager._http_session, first_session)

        # Call _init_remote_api a second time (simulates back-to-back inits)
        manager._init_remote_api()

        first_session.close.assert_called_once()
        self.assertIs(manager._http_session, second_session)


class TestProcessAudioBufferRemoteAPI(unittest.TestCase):
    """Test _process_audio_buffer dispatching to remote API engine."""

    def setUp(self):
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        self.manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
        )
        self.manager._voice_commands_enabled = False
        self.manager.text_callbacks = []
        self.manager.action_callbacks = []

    def test_process_audio_buffer_remote_api_success(self):
        """_process_audio_buffer snapshots session under lock and dispatches to remote API."""
        from unittest.mock import patch

        with patch.object(
            self.manager, "_transcribe_with_remote_api", return_value="hello"
        ) as mock_transcribe:
            self.manager._process_audio_buffer([b"audio-data"])

        mock_transcribe.assert_called_once()
        args, _ = mock_transcribe.call_args
        self.assertEqual(args[0], [b"audio-data"])
        self.assertIs(args[1], self.manager._http_session)

    def test_process_audio_buffer_remote_api_session_none_returns_early(self):
        """_process_audio_buffer returns early when _http_session is None."""
        from unittest.mock import patch

        self.manager._http_session = None

        with patch.object(self.manager, "_transcribe_with_remote_api") as mock_transcribe:
            self.manager._process_audio_buffer([b"audio-data"])

        mock_transcribe.assert_not_called()


class TestReinitializeAfterResumeSessionClose(unittest.TestCase):
    """Test that reinitialize_after_resume closes the HTTP session."""

    def test_reinitialize_after_resume_closes_http_session(self):
        """reinitialize_after_resume calls session.close() before nulling _http_session."""
        from unittest.mock import patch

        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()

        manager = SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
        )

        session = manager._http_session

        with patch.object(manager, "_init_remote_api"):
            manager.reinitialize_after_resume()

        session.close.assert_called_once()
        self.assertIsNone(manager._http_session)


class TestRemoteApiTimeout(unittest.TestCase):
    """Tests for configurable speech_recognition.remote_api_timeout_seconds."""

    def _make_manager(self, **kwargs: object) -> object:
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()
        return SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
            **kwargs,
        )

    def test_default_timeout_is_30_seconds_for_both_endpoints(self) -> None:
        """Default remote_api_timeout_seconds stays 30.0 s on OpenAI and whisper.cpp calls."""
        manager = self._make_manager()
        self.assertEqual(manager.remote_api_timeout_seconds, 30.0)

        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {"text": "hello"}
        manager._http_session.post.return_value = mock_resp

        manager._try_openai_api(b"wav", "en", {}, manager._http_session)
        self.assertEqual(manager._http_session.post.call_args.kwargs["timeout"], 30.0)

        manager._http_session.post.reset_mock()
        manager._try_whispercpp_server_api(b"wav", "en", {}, manager._http_session)
        self.assertEqual(manager._http_session.post.call_args.kwargs["timeout"], 30.0)

    def test_custom_timeout_propagates_to_openai_retry_and_whispercpp(self) -> None:
        """Configured timeout reaches OpenAI initial + retry calls and whisper.cpp /inference."""
        mock_dict = MagicMock()
        mock_dict.terms_enabled.return_value = True
        mock_dict.build_bias_terms.return_value = ["VocaLinux"]
        mock_dict.build_prompt.return_value = "VocaLinux"

        manager = self._make_manager(
            remote_api_timeout_seconds=180,
            dictionary_manager=mock_dict,
        )
        self.assertEqual(manager.remote_api_timeout_seconds, 180.0)

        rejected = MagicMock(status_code=422)
        accepted = MagicMock(status_code=200)
        accepted.json.return_value = {"text": "retried"}
        manager._http_session.post.side_effect = [rejected, accepted]

        text = manager._try_openai_api(b"wav", "en", {}, manager._http_session)
        self.assertEqual(text, "retried")
        self.assertEqual(manager._http_session.post.call_count, 2)
        for call in manager._http_session.post.call_args_list:
            self.assertEqual(call.kwargs["timeout"], 180.0)

        manager._http_session.post.reset_mock()
        manager._http_session.post.side_effect = None
        manager._http_session.post.return_value = accepted
        text = manager._try_whispercpp_server_api(b"wav", "en", {}, manager._http_session)
        self.assertEqual(text, "retried")
        self.assertEqual(manager._http_session.post.call_args.kwargs["timeout"], 180.0)

    def test_reconfigure_updates_and_validates_remote_api_timeout(self) -> None:
        """Hot and full reconfigure validate/clamp remote_api_timeout_seconds."""
        manager = self._make_manager()

        manager.reconfigure(remote_api_timeout_seconds=120.5)
        self.assertEqual(manager.remote_api_timeout_seconds, 120.5)

        manager.reconfigure(remote_api_timeout_seconds=True)
        self.assertEqual(manager.remote_api_timeout_seconds, 30.0)

        manager.reconfigure(remote_api_timeout_seconds=0)
        self.assertEqual(manager.remote_api_timeout_seconds, 30.0)

        manager.reconfigure(remote_api_timeout_seconds=9999)
        self.assertEqual(manager.remote_api_timeout_seconds, 600.0)

        manager.reconfigure(
            remote_api_endpoint="/v1/audio/transcriptions", remote_api_timeout_seconds=95
        )
        self.assertEqual(manager.remote_api_timeout_seconds, 95.0)


if __name__ == "__main__":
    unittest.main()


class TestRemoteApiFailureReporting(unittest.TestCase):
    """A failed remote request is logged with its actual cause and types nothing.

    Before this, every failure except a plain connection error was logged at
    debug level and the caller reported "Cannot connect to server", including
    a read timeout against a server that was up but slow.
    """

    LOGGER = "vocalinux.speech_recognition.recognition_manager"
    HELPERS = (
        ("/v1/audio/transcriptions", "_try_openai_api"),
        ("/inference", "_try_whispercpp_server_api"),
    )

    def _make_manager(self, endpoint: str = "/v1/audio/transcriptions") -> Any:
        SpeechRecognitionManager = _import_manager()
        _setup_requests_get_ok()
        return SpeechRecognitionManager(
            engine="remote_api",
            remote_api_url="http://localhost:9090",
            remote_api_endpoint=endpoint,
            remote_api_timeout_seconds=3,
        )

    def _call_each_helper(self) -> Iterator[tuple[str, Any, list[str]]]:
        """Yield (helper name, result, ERROR messages) for both API formats."""
        for endpoint, helper in self.HELPERS:
            manager = self._make_manager(endpoint)
            with self.assertLogs(self.LOGGER, level="DEBUG") as logs:
                result = getattr(manager, helper)(b"wav", "en", {}, manager._http_session)
            errors = [r.getMessage() for r in logs.records if r.levelname == "ERROR"]
            yield helper, result, errors

    def _assert_single_error(self, expected: Sequence[str], unexpected: Sequence[str] = ()) -> None:
        for helper, result, errors in self._call_each_helper():
            with self.subTest(helper=helper):
                self.assertIsNone(result)
                self.assertEqual(len(errors), 1, errors)
                for text in expected:
                    self.assertIn(text, errors[0])
                for text in unexpected:
                    self.assertNotIn(text, errors[0])

    def test_read_timeout_names_the_timeout_and_the_setting(self) -> None:
        """A slow server is reported as a timeout, not as unreachable."""
        _setup_requests_post_error(real_requests.exceptions.ReadTimeout("read timed out"))

        self._assert_single_error(
            expected=(
                "did not respond within 3 s",
                "speech_recognition.remote_api_timeout_seconds",
                "http://localhost:9090",
            ),
            unexpected=("Cannot connect",),
        )

    def test_connect_timeout_is_reported_as_a_connection_failure(self) -> None:
        """ConnectTimeout is a Timeout too, but the server was never reached."""
        _setup_requests_post_error(real_requests.exceptions.ConnectTimeout("connect timed out"))

        self._assert_single_error(
            expected=("Cannot connect to remote server", "no connection within 3 s"),
            unexpected=("did not respond",),
        )

    def test_connection_error_is_reported_as_a_connection_failure(self) -> None:
        """A refused connection keeps the existing 'Cannot connect' message."""
        _setup_requests_post_error(
            real_requests.exceptions.ConnectionError("[Errno 111] Connection refused")
        )

        self._assert_single_error(
            expected=("Cannot connect to remote server", "Connection refused"),
            unexpected=("did not respond",),
        )

    def test_http_error_status_includes_the_code(self) -> None:
        """An HTTP error status is logged with its code and reason."""
        _setup_requests_post_status(503, _http_error(503, "Service Unavailable"))

        self._assert_single_error(
            expected=("HTTP 503 Service Unavailable",),
            unexpected=("Cannot connect", "did not respond"),
        )

    def test_http_auth_error_points_at_the_api_key(self) -> None:
        """401 and 403 hint at the API key."""
        for status, reason in ((401, "Unauthorized"), (403, "Forbidden")):
            with self.subTest(status=status):
                _setup_requests_post_status(status, _http_error(status, reason))
                self._assert_single_error(expected=(f"HTTP {status} {reason}", "API key"))

    def test_http_404_points_at_the_endpoint(self) -> None:
        """404 is an HTTP error with the code, not a silent format probe."""
        _setup_requests_post_status(404, _http_error(404, "Not Found"))

        self._assert_single_error(expected=("HTTP 404 Not Found", "endpoint"))

    def test_http_error_body_is_logged_at_debug_only(self) -> None:
        """The server's error body helps debugging but stays out of the ERROR line."""
        _setup_requests_post_status(
            500, _http_error(500, "Internal Server Error", body='{"error": "model crashed"}')
        )
        manager = self._make_manager()

        with self.assertLogs(self.LOGGER, level="DEBUG") as logs:
            manager._try_openai_api(b"wav", "en", {}, manager._http_session)

        debug = [r.getMessage() for r in logs.records if r.levelname == "DEBUG"]
        errors = [r.getMessage() for r in logs.records if r.levelname == "ERROR"]
        self.assertTrue(any("model crashed" in message for message in debug), debug)
        self.assertNotIn("model crashed", errors[0])

    def test_non_json_response_is_an_unexpected_format(self) -> None:
        """A 200 that is not JSON (e.g. an HTML page) is reported as a format problem."""
        mock_post = _setup_requests_post_ok(None)
        mock_post.return_value.json.side_effect = real_requests.exceptions.JSONDecodeError(
            "Expecting value", "<html>", 0
        )

        self._assert_single_error(
            expected=("unexpected response format",),
            unexpected=("Cannot connect", "did not respond"),
        )

    def test_whispercpp_non_object_response_is_an_unexpected_format(self) -> None:
        """whisper.cpp /inference must answer with a JSON object."""
        _setup_requests_post_ok(["not", "an", "object"])
        manager = self._make_manager("/inference")

        with self.assertLogs(self.LOGGER, level="ERROR") as logs:
            result = manager._try_whispercpp_server_api(b"wav", "en", {}, manager._http_session)

        self.assertIsNone(result)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("unexpected response format", logs.records[0].getMessage())
        self.assertIn("list", logs.records[0].getMessage())

    def test_http_error_without_reason_still_names_the_code(self) -> None:
        """Servers that send no reason phrase are still reported by status code."""
        _setup_requests_post_status(418, _http_error(418, ""))

        self._assert_single_error(expected=("returned HTTP 418.",))

    def test_other_request_failure_is_reported_with_its_cause(self) -> None:
        """A requests failure that is neither timeout, HTTP nor connection is still an ERROR."""
        _setup_requests_post_error(
            real_requests.exceptions.TooManyRedirects("Exceeded 30 redirects.")
        )

        self._assert_single_error(
            expected=("Remote API request to", "Exceeded 30 redirects."),
            unexpected=("Cannot connect", "did not respond"),
        )

    def test_unexpected_exception_is_logged_with_traceback(self) -> None:
        """A bug-shaped failure is still an ERROR, with the traceback attached."""
        _setup_requests_post_error(RuntimeError("boom"))

        for helper, result, errors in self._call_each_helper():
            with self.subTest(helper=helper):
                self.assertIsNone(result)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("boom", errors[0])

        manager = self._make_manager()
        with self.assertLogs(self.LOGGER, level="ERROR") as logs:
            manager._try_openai_api(b"wav", "en", {}, manager._http_session)
        self.assertIsNotNone(logs.records[0].exc_info)

    def test_transcription_timeout_logs_one_accurate_error_and_types_nothing(self) -> None:
        """End to end: the v0.19.0 repro (3 s timeout, slow server) no longer blames the network."""
        _setup_requests_post_error(real_requests.exceptions.ReadTimeout("read timed out"))

        for endpoint, _helper in self.HELPERS:
            with self.subTest(endpoint=endpoint):
                manager = self._make_manager(endpoint)
                with self.assertLogs(self.LOGGER, level="DEBUG") as logs:
                    text = manager._transcribe_with_remote_api(
                        [b"\x00\x00" * 1600], manager._http_session
                    )

                self.assertEqual(text, "")
                errors = [r.getMessage() for r in logs.records if r.levelname == "ERROR"]
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("did not respond within 3 s", errors[0])
                self.assertFalse(
                    any("Cannot connect" in r.getMessage() for r in logs.records),
                    [r.getMessage() for r in logs.records],
                )
