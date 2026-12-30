"""Tie the Flatpak's dependency set back to the lock that everything else uses.

`packaging/flatpak/python3-dependencies.yaml` was generated once from a package
list typed on a command line, then hand-edited, then never compared to anything.
By 2026-09-10 ten of its fifteen shared packages were behind
`requirements/runtime.txt` and two more (pydub, lxml) were still built after
#705 deleted them for having no imports in `src/`.

The one that mattered was pywhispercpp 1.4.1, under the project's own
`>=1.5.0`. Nothing could catch it: the Flatpak installs the project with
`pip3 install --no-deps`, so the constraint in `pyproject.toml` is never
evaluated, and `recognition_manager.py` degrades GPU `context_params` below
1.5.0, so Flatpak users lost that quietly rather than loudly.

`packaging/appimage/build.sh` has done this check for the AppImage since #743.
These are the Flatpak's, and they run offline: `scripts/sync_flatpak_deps.py`
needs PyPI to look a URL up, but everything asserted here is already in the
repo.
"""

import re
import tomllib
from pathlib import Path

import pytest
import yaml
from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

#: ggml SIMD options pinned off for the portable x86-64 baseline in every
#: packaged pywhispercpp build (#957). GGML_NATIVE=OFF alone leaves each of
#: these on while ggml's native default is on.
PORTABLE_GGML_OPTIONS = (
    "GGML_NATIVE",
    "GGML_SSE42",
    "GGML_AVX",
    "GGML_AVX2",
    "GGML_BMI2",
    "GGML_FMA",
    "GGML_F16C",
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = REPO_ROOT / "pyproject.toml"
#: runtime + [vad] and runtime + [parakeet]; both come from the same uv.lock.
EXPORTS = (
    REPO_ROOT / "requirements" / "vad.txt",
    REPO_ROOT / "requirements" / "parakeet.txt",
)
FLATPAK_DIR = REPO_ROOT / "packaging" / "flatpak"
DEPS_YAML = FLATPAK_DIR / "python3-dependencies.yaml"
MANIFEST = FLATPAK_DIR / "com.vocalinux.Vocalinux.yml"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "flatpak.yml"

#: Kept in step with scripts/sync_flatpak_deps.py, which resolves the same
#: markers when it picks a version. GNOME 50 is a freedesktop 25.08 base.
TARGET_ENV = {
    "sys_platform": "linux",
    "platform_system": "Linux",
    "platform_machine": "x86_64",
    "os_name": "posix",
    "python_version": "3.13",
    "python_full_version": "3.13.0",
    "implementation_name": "cpython",
    "platform_python_implementation": "CPython",
    "extra": "",
}

#: org.gnome.Platform//50 ships these. PyGObject is already absent from the
#: export, which `just lock` builds with --no-emit-package pygobject.
RUNTIME_PROVIDED = {"pycairo"}

#: Build backends for the sdists the sandbox compiles under
#: --no-build-isolation. Never imported at runtime, so never in the export.
BUILD_BACKENDS = {"meson-python", "pyproject-metadata"}
BINARY_ONLY = {"onnxruntime", "sherpa-onnx", "sherpa-onnx-core"}
FLATPAK_ARCHES = ("x86_64", "aarch64")


def _locked() -> dict:
    """Every package the exports select for the Flatpak target: version, digests."""
    merged: dict = {}
    for export in EXPORTS:
        for name, locked in _locked_from(export).items():
            if name in merged:
                assert merged[name]["version"] == locked["version"], (
                    f"{name} resolves to {merged[name]['version']} and"
                    f" {locked['version']} across the Flatpak's exports. Run `just lock`."
                )
                merged[name]["hashes"] |= locked["hashes"]
            else:
                merged[name] = locked
    return merged


def _locked_from(export: Path) -> dict:
    """Every package one export selects for the Flatpak target: version, digests."""
    selected = {}
    current = None
    for raw in export.read_text(encoding="utf-8").splitlines():
        line = raw.strip().rstrip("\\").strip()
        if not line or line.startswith("#"):
            continue
        head = re.match(r"^([A-Za-z0-9._-]+)==([^ ;]+)\s*(?:;\s*(.*))?$", line)
        if head:
            name, version, marker = head.groups()
            current = None
            if marker and not Marker(marker).evaluate(TARGET_ENV):
                continue
            current = canonicalize_name(name)
            selected[current] = {"version": version, "hashes": set()}
            continue
        digest = re.match(r"^--hash=sha256:([0-9a-f]{64})$", line)
        if digest and current:
            selected[current]["hashes"].add(digest.group(1))
    return selected


def _flatpak_sources() -> list[dict[str, str | None]]:
    """Every PyPI artifact the Flatpak downloads: name, version, digest, filename."""
    lines = DEPS_YAML.read_text(encoding="utf-8").splitlines()
    sources = []
    for index, line in enumerate(lines):
        url = re.match(r"^\s*url: https://files\.pythonhosted\.org/\S+/([^/\s]+)$", line)
        if not url:
            continue
        filename = url.group(1)
        digest = re.match(r"^\s*sha256: ([0-9a-f]{64})\s*$", lines[index + 1])
        assert digest, f"{DEPS_YAML.name}:{index + 2}: PyPI source with no sha256 under it"
        arch_match = (
            re.match(r"^\s*only-arches: \[([a-z0-9_]+)\]\s*$", lines[index + 2])
            if index + 2 < len(lines)
            else None
        )
        if filename.endswith(".whl"):
            name, version = filename.split("-")[0], filename.split("-")[1]
        else:
            base = re.sub(r"\.(tar\.gz|zip|tar\.bz2)$", "", filename)
            name, _, version = base.rpartition("-")
        sources.append(
            {
                "name": canonicalize_name(name),
                "version": version,
                "sha256": digest.group(1),
                "filename": filename,
                "only_arches": arch_match.group(1) if arch_match else None,
            }
        )
    assert sources, "no PyPI sources found; the parser and the file disagree"
    return sources


def _flatpak_versions() -> dict:
    return {source["name"]: source["version"] for source in _flatpak_sources()}


def test_the_project_is_installed_without_deps() -> None:
    """The reason every other test here has to exist.

    `--no-deps` is correct (the runtime provides PyGObject and the modules
    below provide the rest), but it means pip never reads `pyproject.toml`'s
    constraints. Nothing inside a Flatpak build can notice a dependency that
    violates them, so the check has to live out here.
    """
    assert "pip3 install --no-deps" in MANIFEST.read_text(encoding="utf-8")


@pytest.mark.parametrize("source", _flatpak_sources(), ids=lambda s: s["name"])
def test_every_source_is_the_version_the_lock_resolved(source: dict[str, str]) -> None:
    """A version here that uv did not resolve is a package nothing tested."""
    if source["name"] in BUILD_BACKENDS:
        pytest.skip("build backend; absent from the runtime export by design")
    locked = _locked().get(source["name"])
    assert locked, (
        f"{source['name']} is built by the Flatpak but the lock does not"
        " resolve it for Linux. Drop its module, or add it to pyproject.toml."
    )
    assert source["version"] == locked["version"], (
        f"{source['name']}: Flatpak builds {source['version']},"
        f" the lock pins {locked['version']}."
        " Run `just flatpak-deps`."
    )


@pytest.mark.parametrize("source", _flatpak_sources(), ids=lambda s: s["name"])
def test_every_digest_is_one_uv_recorded(source: dict[str, str]) -> None:
    """The bytes the Flatpak fetches are the bytes in uv.lock, not merely the
    same version number. A digest uv never saw is an artifact nothing pinned."""
    if source["name"] in BUILD_BACKENDS:
        pytest.skip("build backend; absent from the runtime export by design")
    hashes = _locked()[source["name"]]["hashes"]
    assert source["sha256"] in hashes, (
        f"{source['filename']} carries a digest absent from"
        " requirements/vad.txt and requirements/parakeet.txt. Run `just flatpak-deps`."
    )


def test_the_flatpak_carries_every_exported_dependency() -> None:
    """A missing one fails at first launch, not at build time, because the
    project is installed with --no-deps and nothing resolves the gap."""
    missing = sorted(set(_locked()) - set(_flatpak_versions()) - RUNTIME_PROVIDED)
    assert not missing, (
        "the lock resolves these for Linux and the Flatpak does not build them:"
        f" {', '.join(missing)}"
    )


def test_every_vad_extra_package_is_built_by_the_flatpak() -> None:
    """Keep optional VAD dependencies in the Flatpak export (#969)."""
    with PYPROJECT.open("rb") as handle:
        vad_dependencies = tomllib.load(handle)["project"]["optional-dependencies"]["vad"]
    vad_packages = {
        canonicalize_name(Requirement(dependency).name) for dependency in vad_dependencies
    }
    missing = sorted(vad_packages - set(_flatpak_versions()))
    assert not missing, f"the Flatpak does not build [vad] packages: {', '.join(missing)}"


def test_every_parakeet_extra_package_is_built_by_the_flatpak() -> None:
    """A saved `"engine": "parakeet"` config must start in the Flatpak (#1032)."""
    with PYPROJECT.open("rb") as handle:
        parakeet_dependencies = tomllib.load(handle)["project"]["optional-dependencies"]["parakeet"]
    parakeet_packages = {
        canonicalize_name(Requirement(dependency).name)
        for dependency in parakeet_dependencies
        if Requirement(dependency).marker is None
        or Requirement(dependency).marker.evaluate(TARGET_ENV)
    }
    missing = sorted(parakeet_packages - set(_flatpak_versions()))
    assert not missing, f"the Flatpak does not build [parakeet] packages: {', '.join(missing)}"


def test_the_silero_model_is_included_as_package_data() -> None:
    """The Flatpak app install must ship the model alongside Silero VAD."""
    with PYPROJECT.open("rb") as handle:
        package_data = tomllib.load(handle)["tool"]["setuptools"]["package-data"]
    assert "data/*.onnx" in package_data["vocalinux.speech_recognition"]
    assert (
        REPO_ROOT / "src" / "vocalinux" / "speech_recognition" / "data" / "silero_vad.onnx"
    ).is_file()


def test_each_binary_only_package_has_one_wheel_per_flatpak_architecture() -> None:
    """Each binary-only wheel is restricted to its matching Flatpak architecture."""
    sources = _flatpak_sources()
    for name in BINARY_ONLY:
        package_sources = [
            source
            for source in sources
            if source["name"] == name and source["filename"] is not None
        ]
        for arch in FLATPAK_ARCHES:
            arch_sources = [
                source for source in package_sources if source["filename"].endswith(f"_{arch}.whl")
            ]
            assert (
                len(arch_sources) == 1
            ), f"{name} needs exactly one wheel for {arch}, found {len(arch_sources)}"
            source = arch_sources[0]
            assert (
                source["only_arches"] == arch
            ), f"{source['filename']} must carry only-arches: [{arch}]"


def test_the_flatpak_builds_nothing_the_lock_does_not_resolve() -> None:
    """#705 deleted pydub, lxml, tqdm and python-xlib from `pyproject.toml`.

    Two of those four came back through the dependency chain: pywhispercpp
    needs tqdm and pynput needs python-xlib, so the lock still resolves them
    and the Flatpak must still build them. pydub and lxml are the ones with no
    path back, and they stayed here for four months. Compare against the
    resolved set rather than the direct one, or this test deletes two packages
    the Flatpak needs.
    """
    extra = sorted(set(_flatpak_versions()) - set(_locked()) - BUILD_BACKENDS)
    assert not extra, (
        f"the Flatpak builds packages nothing depends on: {', '.join(extra)}."
        " Delete their modules from python3-dependencies.yaml."
    )


def test_pywhispercpp_satisfies_the_projects_own_floor() -> None:
    """The finding this file was written for. Stated as the constraint rather
    than a literal, so bumping the floor cannot leave the check behind it."""
    with PYPROJECT.open("rb") as handle:
        dependencies = tomllib.load(handle)["project"]["dependencies"]
    spec = next(d for d in dependencies if canonicalize_name(d.split(">")[0]) == "pywhispercpp")
    constraint = SpecifierSet(spec[len("pywhispercpp") :])
    shipped = _flatpak_versions()["pywhispercpp"]
    assert Version(shipped) in constraint, (
        f"the Flatpak ships pywhispercpp {shipped}, outside the project's own"
        f" {constraint}. recognition_manager.py degrades GPU context_params"
        " below 1.5.0, so this is silent for the user."
    )


def test_the_version_injection_names_the_version_being_built() -> None:
    """pywhispercpp's sdist carries no version.txt and its setup() takes no
    version= argument, so the module rewrites setup.py before building and
    spells the version out four times. All four have to agree with the tarball
    actually downloaded, or the build renames a directory tar just wrote.
    """
    module = re.search(
        r"^  - name: python3-pywhispercpp$(.*?)(?=^  - name: |\Z)",
        DEPS_YAML.read_text(encoding="utf-8"),
        re.M | re.S,
    )
    assert module, "the pywhispercpp module is gone; this test needs rewriting"
    spelled = set(re.findall(r"pywhispercpp-(\d+(?:\.\d+)+)(?![\d.]\d)", module.group(1)))
    spelled |= set(re.findall(r"PYWHISPERCPP_VERSION=(\d+(?:\.\d+)+)", module.group(1)))
    spelled |= set(re.findall(r'version=\\"(\d+(?:\.\d+)+)\\"', module.group(1)))
    assert spelled == {_flatpak_versions()["pywhispercpp"]}, (
        f"the pywhispercpp module spells out {sorted(spelled)}; the tarball it"
        f" downloads is {_flatpak_versions()['pywhispercpp']}"
    )


def test_the_vulkan_build_does_not_borrow_the_builders_instruction_set() -> None:
    """GGML_NATIVE is ggml's default and puts -march=native on libggml-cpu, so
    the Flatpak inherits whichever instruction set the builder has, and the
    result SIGILLs on any CPU without it (#938). OFF alone is not the portable
    baseline either: while the native default is on, ggml turns every GGML_*
    SIMD option on, still compiling -mavx2 -mfma and dying on pre-Haswell CPUs
    (#957), so each option must be pinned off for the plain x86-64 baseline."""
    module = re.search(
        r"^  - name: python3-pywhispercpp$(.*?)(?=^  - name: |\Z)",
        DEPS_YAML.read_text(encoding="utf-8"),
        re.M | re.S,
    )
    assert module, "the pywhispercpp module is gone; this test needs rewriting"
    command_lines = [
        line for line in module.group(1).splitlines() if not line.lstrip().startswith("#")
    ]
    install_line = next((line for line in command_lines if "pip3 install" in line), "")
    assert install_line, "the pywhispercpp pip3 install line is gone"
    for flag in PORTABLE_GGML_OPTIONS:
        assert f"-D{flag}=OFF" in install_line, (
            f"the Flatpak build does not pin {flag} off; the package runs on"
            " CPUs the builder's instruction set does not describe"
        )


def test_the_manifest_env_agrees_with_the_module() -> None:
    """build-options.env sets PYWHISPERCPP_VERSION for the whole build. Left
    behind, it tells the build one version while the module builds another."""
    declared = re.search(r'PYWHISPERCPP_VERSION: "([^"]+)"', MANIFEST.read_text(encoding="utf-8"))
    assert declared, "the manifest no longer sets PYWHISPERCPP_VERSION"
    assert declared.group(1) == _flatpak_versions()["pywhispercpp"]


@pytest.mark.parametrize("source", _flatpak_sources(), ids=lambda s: s["name"])
def test_no_source_is_pinned_to_one_python_abi(source: dict[str, str]) -> None:
    """Keep universal wheels or sdists except binary-only runtime wheels.

    Binary-only wheels must match the CPython ABI of GNOME 50, or carry no
    Python ABI at all (py3-none, as sherpa-onnx-core ships). An unrelated ABI
    tag would make a runtime Python bump fail during the offline build.
    """
    if not source["filename"].endswith(".whl"):
        return
    if source["name"] in BINARY_ONLY:
        python_tag = TARGET_ENV["python_version"].replace(".", "")
        assert re.search(
            rf"-(cp{python_tag}-cp{python_tag}|py3-none)-manylinux[^-]*_(x86_64|aarch64)\.whl$",
            source["filename"],
        ), f"{source['filename']} is not a wheel for the Flatpak's CPython runtime"
    else:
        assert source["filename"].endswith("-none-any.whl"), (
            f"{source['filename']} is pinned to one interpreter ABI; take the sdist"
            " and let the sandbox build it against the SDK's own Python"
        )


def _on_event_block(event: str) -> str:
    """The body of one `on:` event, up to the next same-indent key."""
    match = re.search(
        rf"^  {re.escape(event)}:\n(.*?)(?=^  [a-z_]+:|\Z)",
        WORKFLOW.read_text(encoding="utf-8"),
        re.M | re.S,
    )
    assert match, f"flatpak.yml has no on.{event} block"
    return match.group(1)


def test_the_overlay_layer_shell_typelib_is_bundled() -> None:
    """dictation_overlay.py soft-imports GtkLayerShell-0.1; without it the
    overlay is a plain toplevel that KWin lists in the taskbar (#1030). The
    GNOME runtime does not ship it, so the manifest builds it with
    introspection, pinned like every other module, and GI_TYPELIB_PATH must
    reach /app where the typelib lands."""
    manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
    modules = [m for m in manifest["modules"] if isinstance(m, dict)]
    layer_shell = next((m for m in modules if m["name"] == "gtk-layer-shell"), None)
    assert layer_shell, "the Flatpak manifest has no gtk-layer-shell module"
    assert layer_shell["buildsystem"] == "meson"
    assert "-Dintrospection=true" in layer_shell["config-opts"]
    assert "/lib/girepository-1.0" not in layer_shell.get("cleanup", [])
    (source,) = layer_shell["sources"]
    assert source["type"] == "archive"
    assert re.fullmatch(
        r"https://github\.com/wmww/gtk-layer-shell/archive/refs/tags/v[\d.]+\.tar\.gz",
        source["url"],
    ), f"{source['url']} is not a release tag archive"
    assert re.fullmatch(r"[0-9a-f]{64}", source["sha256"])
    assert "--env=GI_TYPELIB_PATH=/app/lib/girepository-1.0" in manifest["finish-args"]


def test_a_lock_refresh_reaches_the_flatpak_build() -> None:
    """The manifest is generated from requirements/, so a change there changes
    what the Flatpak ships. Without the path filter, `just lock` could move
    every version in it and start no Flatpak job."""
    text = WORKFLOW.read_text(encoding="utf-8")
    assert text.count("'requirements/**'") >= 2, (
        "flatpak.yml does not watch requirements/**, so a lock refresh changes"
        " what the Flatpak builds and runs no build"
    )


def test_prs_skip_the_flatpak_build_when_only_src_changed() -> None:
    """numpy and pywhispercpp compile from source. A text-injection PR does
    not need that. push to main still watches src/** so a sandbox install
    break still fails the default branch."""
    assert "'src/**'" not in _on_event_block("pull_request")
    assert "'src/**'" in _on_event_block("push")


def test_builder_cache_key_is_a_prefix_the_action_can_restore() -> None:
    """The action restore-keys is `flatpak-builder-${arch}`.

    cache-key is passed through as `${cache-key}-${arch}`. A key of
    `flatpak-builder-${hash}` becomes `flatpak-builder-${hash}-x86_64`,
    which does not start with `flatpak-builder-x86_64`, so a packaging
    hash change discarded the previous .flatpak-builder cache and
    recompiled numpy and pywhispercpp from scratch (~18 min). Putting
    `${{ matrix.arch }}` in the key first makes the fallback match.
    """
    assert (
        "cache-key: flatpak-builder-${{ matrix.arch }}-"
        "${{ hashFiles('packaging/flatpak/**') }}" in WORKFLOW.read_text(encoding="utf-8")
    )


def test_spirv_headers_are_built_before_pywhispercpp() -> None:
    """whisper.cpp's Vulkan backend calls find_package(SPIRV-Headers) since
    pywhispercpp 1.5.1 and org.gnome.Sdk//50 has no such config, so the module
    must exist, be pinned, and precede the Python dependencies that build it."""
    modules = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))["modules"]
    names = [m if isinstance(m, str) else m["name"] for m in modules]
    assert "spirv-headers" in names, "the Flatpak no longer builds SPIRV-Headers"
    assert names.index("spirv-headers") < names.index("python3-dependencies.yaml")
    spirv = modules[names.index("spirv-headers")]
    assert all(re.fullmatch(r"[0-9a-f]{64}", src.get("sha256", "")) for src in spirv["sources"])
    assert spirv.get("cleanup") == ["*"], "build-only headers must not ship in /app"


def test_spirv_headers_module_installs_the_khronos_archive_with_cmake() -> None:
    """Only a CMake install of the SPIRV-Headers tree writes the
    SPIRV-HeadersConfig.cmake that find_package() needs; an empty source list,
    a non-archive source or another Khronos repository all leave it missing."""
    modules = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))["modules"]
    (spirv,) = [m for m in modules if isinstance(m, dict) and m["name"] == "spirv-headers"]
    assert spirv["buildsystem"] in {"cmake", "cmake-ninja"}
    assert spirv["sources"], "the spirv-headers module has nothing to build"
    for src in spirv["sources"]:
        assert src["type"] == "archive"
        assert re.fullmatch(
            r"https://github\.com/KhronosGroup/SPIRV-Headers/archive/refs/tags/"
            r"vulkan-sdk-[0-9.]+\.tar\.gz",
            src["url"],
        ), src["url"]


def test_the_pywhispercpp_module_fails_on_a_broken_library() -> None:
    """ggml's Vulkan shader generator skips a shader when fork() fails, so a
    builder short of processes links a libggml-vulkan with undefined symbols.
    available_engines() hides the ImportError, so only an import inside the
    module, after the libraries are linked, stops that build from being cached
    and shipped without whisper.cpp."""
    module = re.search(
        r"^  - name: python3-pywhispercpp$(.*?)(?=^  - name: |\Z)",
        DEPS_YAML.read_text(encoding="utf-8"),
        re.M | re.S,
    )
    assert module, "the pywhispercpp module is gone; this test needs rewriting"
    commands = module.group(1).split("    sources:")[0]
    link = commands.find("ln -sf")
    check = commands.find('python3 -c "from pywhispercpp.model import Model"')
    assert link != -1, "the pywhispercpp libraries are no longer linked onto /app/lib"
    assert check > link, "pywhispercpp is not imported after its libraries are linked"
    install_line = next(line for line in commands.splitlines() if "pip3 install" in line)
    assert (
        "CMAKE_BUILD_PARALLEL_LEVEL=" in install_line
    ), "the Vulkan shader build runs unbounded and can fail to fork on CI"
