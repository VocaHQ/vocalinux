#!/usr/bin/env python3
"""Record locked Python versions at build time and audit the installed Snap.

Only recording uses packaging, from the locked build toolchain. The packaged
audit needs only the standard library and the runtime it is checking.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.metadata
import json
import re
import runpy
import sys
from pathlib import Path

MANIFEST = Path("usr/share/vocalinux/python-inputs.json")
# Snapcraft build-info manifest (snapcore/action-build enables it by default).
SNAPCRAFT_MANIFEST = Path("snap/manifest.yaml")
# Stage packages are not pinned; these floors fail the artifact gate when the
# archive hands us a release older than a Canonical security notice requires.
STAGE_PACKAGE_FLOORS = {
    # USN-9208-1 (alsa-lib: CVE-2026-90781, CVE-2026-96674), Ubuntu 24.04.
    "libasound2t64": "1.2.11-1ubuntu0.5",
    "libasound2-data": "1.2.11-1ubuntu0.5",
    # USN-9842-1 (gdk-pixbuf: CVE-2026-81893), Ubuntu 24.04.
    "libgdk-pixbuf2.0-common": "2.42.10+dfsg-3ubuntu3.4",
}
_STAGE_ENTRY = re.compile(
    r"""^\s*-\s*['"]?([a-z0-9][a-z0-9+.-]*)(?::[a-z0-9-]+)?=([^\s'"]+)['"]?\s*$"""
)


def normalize(name: str) -> str:
    """Normalize a Python distribution name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def locked_versions(export: Path) -> dict[str, str]:
    """Evaluate the complete export for the build interpreter, rejecting GI."""
    from packaging.requirements import Requirement

    expected = {}
    blocks = re.split(r"(?=^[A-Za-z0-9_.-]+==)", export.read_text(), flags=re.MULTILINE)[1:]
    if not blocks:
        raise RuntimeError(f"No pinned requirements in {export}")
    for block in blocks:
        requirement = Requirement(re.split(r"\s+--hash=|\\", block, maxsplit=1)[0].strip())
        if not re.search(r"--hash=sha256:[0-9a-f]{64}(?:\s|$)", block):
            raise RuntimeError(f"Missing SHA-256 for {requirement.name}")
        name = normalize(requirement.name)
        if name == "pygobject":
            raise RuntimeError("GI must come from the GNOME extension, not pip")
        if requirement.marker and not requirement.marker.evaluate():
            continue
        pins = list(requirement.specifier)
        if len(pins) != 1 or pins[0].operator != "==" or "*" in pins[0].version:
            raise RuntimeError(f"Not an exact pin: {requirement}")
        if name in expected:
            raise RuntimeError(f"Multiple active pins for {name}")
        expected[name] = pins[0].version
    if not expected:
        raise RuntimeError(f"No active requirements in {export}")
    return expected


def audit(root: Path, expected: dict[str, str]) -> Path:
    """Check every bundled distribution, including missing/extra/build packages."""
    site = root / f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
    actual = {}
    for distribution in importlib.metadata.distributions(path=[str(site)]):
        name = normalize(distribution.metadata["Name"])
        if name in actual:
            raise RuntimeError(f"Duplicate installed distribution: {name}")
        actual[name] = distribution.version
    if actual != expected:
        differences = {
            name: {"expected": expected.get(name), "installed": actual.get(name)}
            for name in sorted(expected.keys() | actual.keys())
            if expected.get(name) != actual.get(name)
        }
        raise RuntimeError(f"Snap Python versions differ from the lock: {differences}")
    return site


def _order(char: str) -> int:
    """dpkg's per-character weight: ~ first, then end, then letters, then the rest."""
    if char == "~":
        return -1
    if char.isalpha():
        return ord(char)
    return ord(char) + 256


def _compare_part(left: str, right: str) -> int:
    """Compare an upstream version or revision with dpkg's verrevcmp algorithm."""
    i = j = 0
    while i < len(left) or j < len(right):
        difference = 0
        while (i < len(left) and not left[i].isdigit()) or (
            j < len(right) and not right[j].isdigit()
        ):
            a = _order(left[i]) if i < len(left) and not left[i].isdigit() else 0
            b = _order(right[j]) if j < len(right) and not right[j].isdigit() else 0
            if a != b:
                return -1 if a < b else 1
            i += 1
            j += 1
        while i < len(left) and left[i] == "0":
            i += 1
        while j < len(right) and right[j] == "0":
            j += 1
        while i < len(left) and left[i].isdigit() and j < len(right) and right[j].isdigit():
            if not difference:
                difference = ord(left[i]) - ord(right[j])
            i += 1
            j += 1
        if i < len(left) and left[i].isdigit():
            return 1
        if j < len(right) and right[j].isdigit():
            return -1
        if difference:
            return -1 if difference < 0 else 1
    return 0


def _split_version(version: str) -> tuple[int, str, str]:
    """Split a Debian version into epoch, upstream version and revision."""
    epoch, colon, rest = version.partition(":")
    if not colon:
        epoch, rest = "0", version
    if not epoch.isdigit() or not rest:
        raise ValueError(f"Invalid Debian version: {version!r}")
    upstream, dash, revision = rest.rpartition("-")
    if not dash:
        upstream, revision = rest, ""
    return int(epoch), upstream, revision


def compare_debian_versions(left: str, right: str) -> int:
    """Return -1, 0 or 1 like ``dpkg --compare-versions``, without dpkg."""
    left_epoch, left_upstream, left_revision = _split_version(left)
    right_epoch, right_upstream, right_revision = _split_version(right)
    if left_epoch != right_epoch:
        return -1 if left_epoch < right_epoch else 1
    return _compare_part(left_upstream, right_upstream) or _compare_part(
        left_revision, right_revision
    )


def audit_stage_packages(root: Path) -> None:
    """Fail closed unless every floored stage package meets its security minimum.

    Every ``- name=version`` entry in the build-info manifest counts, from both
    the per-part ``stage-packages`` and ``primed-stage-packages`` lists; the
    lowest recorded version of a package must still meet its floor.
    """
    manifest = root / SNAPCRAFT_MANIFEST
    if not manifest.is_file():
        raise RuntimeError(f"Missing Snapcraft build-info manifest: {manifest}")
    recorded: dict[str, list[str]] = {}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        match = _STAGE_ENTRY.match(line)
        if match:
            recorded.setdefault(match.group(1), []).append(match.group(2))
    for name, floor in sorted(STAGE_PACKAGE_FLOORS.items()):
        if name not in recorded:
            raise RuntimeError(f"Stage package {name} is not recorded in {manifest}")
        for version in recorded[name]:
            if compare_debian_versions(version, floor) < 0:
                raise RuntimeError(
                    f"Stage package {name} {version} is older than the {floor} security floor"
                )


def record(root: Path, source: Path) -> None:
    """Retain the expected versions and original export digests in the payload."""
    for name, expected_version in locked_versions(
        source / "requirements/installer-build.txt"
    ).items():
        if importlib.metadata.version(name) != expected_version:
            raise RuntimeError(f"Build tool {name} differs from its locked version")
    expected = locked_versions(source / "requirements/runtime.txt")
    expected["vocalinux"] = runpy.run_path(str(source / "src/vocalinux/version.py"))["__version__"]
    audit(root, expected)
    manifest = {
        "python": list(sys.version_info[:2]),
        "packages": expected,
        "exports": {
            name: hashlib.sha256((source / "requirements" / name).read_bytes()).hexdigest()
            for name in ("runtime.txt", "installer-build.txt")
        },
    }
    destination = root / MANIFEST
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def smoke(root: Path) -> None:
    """Audit a packaged runtime and import native/UI modules without a model."""
    manifest = json.loads((root / MANIFEST).read_text())
    if manifest["python"] != list(sys.version_info[:2]):
        raise RuntimeError("The Snap is running with a different Python ABI")
    site = audit(root, manifest["packages"])
    audit_stage_packages(root)
    sys.path.insert(0, str(site))
    for name in ("numpy", "requests", "psutil", "pyaudio", "cairo", "evdev", "vocalinux"):
        module = importlib.import_module(name)
        if not module.__file__ or not Path(module.__file__).resolve().is_relative_to(
            site.resolve()
        ):
            raise RuntimeError(f"{name} is shadowed by a platform/host package")
    from vocalinux.utils.pywhispercpp_loader import preload_shared_libraries

    preload_shared_libraries()
    for name in (
        "pywhispercpp.model",
        "vocalinux.main",
        "vocalinux.ui.tray_indicator",
        "vocalinux.speech_recognition.recognition_manager",
        "vocalinux.text_injection.text_injector",
    ):
        importlib.import_module(name)
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk  # noqa: F401

    if Path(gi.__file__).resolve().is_relative_to(site.resolve()):
        raise RuntimeError("The Snap bundled GI instead of using the GNOME platform")
    print(
        "PASS: locked Snap Python versions, stage-package security floors, "
        "native modules and GNOME GTK import"
    )


def main() -> None:
    """Record build inputs or check the installed, confined artifact."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--record", type=Path)
    args = parser.parse_args()
    try:
        if args.record:
            record(args.root, args.record)
        else:
            smoke(args.root)
    except (OSError, ValueError, KeyError, RuntimeError, ImportError) as error:
        parser.exit(1, f"Snap runtime verification failed: {error}\n")


if __name__ == "__main__":
    main()
