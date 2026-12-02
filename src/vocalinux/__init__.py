"""
Vocalinux - A seamless voice dictation system for Linux

Note: GTK-dependent modules are imported lazily in main.py to allow
the package to be imported even when system GTK typelibs are not available.
This is important for pip/pipx installations where PyGObject is installed
but system typelibs (AppIndicator3, etc.) may not be accessible.
"""

import os

# The official onnxruntime Linux wheels (the [vad] extra, bundled in the AppImage,
# Flatpak and native installs) ship Microsoft's 1DS telemetry switched on. A bare
# `import onnxruntime` is enough for it to write a device ID under
# ~/.cache/Microsoft/DeveloperTools/.onnxruntime and upload events to
# mobile.events.data.microsoft.com. ORT_DISABLE_TELEMETRY=1 stops all of it, but the
# native library reads the variable once, when it initializes, so it has to be in
# the environment before anything imports onnxruntime. Every module in this package
# runs this file first, and the engine subprocesses inherit the variable. Set it
# unconditionally: Vocalinux promises no telemetry, so an inherited "0" does not win.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

# Import common types first to avoid circular imports
from .common_types import RecognitionState  # noqa: F401

# Import non-GTK modules that are safe to import at package level
from .utils import ResourceManager

# Single source of truth lives in version.py (also used by pyproject dynamic version).
from .version import __version__  # noqa: F401

# Note: speech_recognition, text_injection, and ui.tray_indicator
# are imported lazily in main.py to handle missing GTK gracefully
