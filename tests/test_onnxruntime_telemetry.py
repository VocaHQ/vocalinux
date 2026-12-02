"""
Vocalinux must keep ONNX Runtime's telemetry off.

The official onnxruntime Linux wheels (the [vad] extra) ship Microsoft's 1DS
telemetry switched on: a bare ``import onnxruntime`` writes a device ID under
``$XDG_CACHE_HOME/Microsoft/DeveloperTools/.onnxruntime`` and uploads events to
mobile.events.data.microsoft.com. ``vocalinux/__init__.py`` sets
``ORT_DISABLE_TELEMETRY=1`` before anything can import it.

Both tests run in a fresh interpreter: the variable is read once, when the
native library initializes, and conftest's module mocks must not stand in for it.
"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SRC_DIR = str(Path(__file__).resolve().parent.parent / "src")

# ONNX Runtime skips telemetry on its own when it sees one of these, which would
# make the second test pass vacuously in CI. The list mirrors the one compiled
# into onnxruntime 1.29.
_CI_VARIABLES = (
    "CI",
    "TF_BUILD",
    "GITHUB_ACTIONS",
    "GITLAB_CI",
    "CIRCLECI",
    "TRAVIS",
    "JENKINS_URL",
    "CODEBUILD_BUILD_ID",
    "BUILDKITE",
    "TEAMCITY_VERSION",
    "APPVEYOR",
    "BITBUCKET_BUILD_NUMBER",
    "ORT_RUNNING_UNIT_TESTS",
)


def _child_env(tmp_path: Path) -> dict[str, str]:
    """Return an environment for a child interpreter that ORT would report from."""
    env = {k: v for k, v in os.environ.items() if k not in _CI_VARIABLES}
    # An inherited "0" must not re-enable telemetry.
    env["ORT_DISABLE_TELEMETRY"] = "0"
    env["XDG_CACHE_HOME"] = str(tmp_path / "cache")
    env["HOME"] = str(tmp_path / "home")
    # If the guard ever regresses, the upload must still not leave this machine:
    # point every proxy at a closed local port.
    for name in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY", "all_proxy"):
        env[name] = "http://127.0.0.1:9"
    env.pop("no_proxy", None)
    env.pop("NO_PROXY", None)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [SRC_DIR, env.get("PYTHONPATH")]))
    return env


def test_importing_vocalinux_disables_onnxruntime_telemetry(tmp_path: Path) -> None:
    """Importing vocalinux forces ORT_DISABLE_TELEMETRY=1, overriding an inherited 0."""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os, vocalinux; print(os.environ['ORT_DISABLE_TELEMETRY'])",
        ],
        env=_child_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "1"


@pytest.mark.skipif(
    importlib.util.find_spec("onnxruntime") is None, reason="onnxruntime not installed"
)
def test_onnxruntime_writes_no_device_id_under_vocalinux(tmp_path: Path) -> None:
    """Loading onnxruntime through vocalinux never starts the 1DS provider.

    Telemetry-enabled builds write the device ID synchronously during import,
    so its absence right after import shows the provider never started.
    """
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import vocalinux.speech_recognition.silero_vad as s; "
            "assert s.is_silero_available()",
        ],
        env=_child_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    telemetry_dir = tmp_path / "cache" / "Microsoft" / "DeveloperTools" / ".onnxruntime"
    assert not telemetry_dir.exists(), sorted(p.name for p in telemetry_dir.iterdir())
