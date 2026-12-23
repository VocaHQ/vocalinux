"""Facts about the Snap build that the rest of the app has to account for.

The snap runs under strict confinement and builds whisper.cpp from source for
the plain x86-64 baseline with no GPU backend (see ``snap/snapcraft.yaml``).
Host GPU tools such as ``nvidia-smi`` and ``vulkaninfo`` are not visible inside
it either, so probing for them only produces misleading "not found" errors.
"""

import logging
import os
import subprocess
import time
from functools import lru_cache
from typing import Mapping, Optional

from .host_process import host_env

logger = logging.getLogger(__name__)

#: Shown wherever the snap would otherwise offer or probe for a GPU backend.
SNAP_GPU_NOTE = (
    "The Snap build runs whisper.cpp on the CPU. For GPU acceleration, "
    "install the AppImage or use install.sh."
)

#: Plugs the global hotkeys need: open /dev/input, and list the keyboards.
_INPUT_PLUGS = ("raw-input", "hardware-observe")

#: Limit for all plug checks together. Callers run on the GTK thread.
_PLUG_CHECK_SECONDS = 2.0


def running_in_snap(environ: Optional[Mapping[str, str]] = None) -> bool:
    """Whether this process runs inside the Vocalinux snap."""
    env = os.environ if environ is None else environ
    return bool(env.get("SNAP_NAME") or env.get("SNAP"))


@lru_cache(maxsize=1)
def missing_snap_input_plugs() -> tuple[str, ...]:
    """Ask snapd which plugs for global hotkeys are not connected.

    ``snapctl is-connected <plug>`` exits 0 when the plug is connected. A plug
    counts as missing if snapctl gives no answer in time, so users still get
    the hint.

    Process-cached (``lru_cache``): every shortcut has its own backend and
    each of them would ask again. A plug connected later is seen after a
    restart, which the hint asks for.
    """
    deadline = time.monotonic() + _PLUG_CHECK_SECONDS
    missing = []
    for plug in _INPUT_PLUGS:
        try:
            result = subprocess.run(
                ["snapctl", "is-connected", plug],
                capture_output=True,
                timeout=deadline - time.monotonic(),
                env=host_env(),
            )
        except (OSError, subprocess.SubprocessError) as e:
            logger.debug(f"Cannot ask snapctl about {plug}: {e}")
            missing.append(plug)
            continue
        if result.returncode != 0:
            missing.append(plug)
    return tuple(missing)
