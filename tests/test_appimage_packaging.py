"""Regression guards for AppImage packaging."""

import re
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
APPIMAGE = REPO_ROOT / "packaging" / "appimage"
BUILD_SH = APPIMAGE / "build.sh"
BOOT_TEST_SH = APPIMAGE / "boot-test.sh"
#: Image name prefix -> the token boot-test.sh matches on ($ID / $ID_LIKE).
BOOT_FAMILIES = {
    "debian": "debian",
    "ubuntu": "ubuntu",
    "fedora": "fedora",
    "archlinux": "arch",
    "opensuse": "suse",
}
PINS = APPIMAGE / "tool_checksums.txt"
REQUIREMENTS = REPO_ROOT / "requirements"
PYPROJECT = REPO_ROOT / "pyproject.toml"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
#: Workflows that build an AppImage, and so decide which distros it runs on.
APPIMAGE_WORKFLOWS = ("unified-pipeline.yml", "release.yml", "nightly.yml")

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


def _pins() -> dict:
    """name -> (kind, value, source) from tool_checksums.txt."""
    pins = {}
    for line in PINS.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, kind, value, source = line.split(None, 3)
        pins[name] = (kind, value, source.strip())
    return pins


def _exported_versions(path: Path) -> dict:
    """package -> version out of a hash-pinned requirements export."""
    return {
        match.group(1).lower(): match.group(2)
        for match in (
            re.match(r"^([A-Za-z0-9._-]+)==([^\s;\\]+)", line)
            for line in path.read_text(encoding="utf-8").splitlines()
        )
        if match
    }


# Typelibs that must ship in the AppImage. xlib/Dbusmenu/GModule/fontconfig are
# transitive GIR deps — pruning them broke Gtk on openSUSE (#585).
REQUIRED_TYPELIBS = (
    "Gtk-3.0",
    "Gdk-3.0",
    "xlib-2.0",
    "GModule-2.0",
    "Dbusmenu-0.4",
    "fontconfig-2.0",
    "Notify-0.7",
)

# Tray stacks are alternates (same order as tray_indicator.py).
INDICATOR_TYPELIBS = (
    "AyatanaAppIndicator3-0.1",
    "AyatanaAppindicator3-0.1",
    "AppIndicator3-0.1",
)


def test_appimage_build_ships_transitive_typelibs():
    text = BUILD_SH.read_text()
    assert "TYPELIBS=(" in text
    # Must not wipe linuxdeploy's typelib set down to a partial allowlist.
    assert 'rm -rf "$APPDIR/usr/lib/girepository-1.0"' not in text
    assert "keeping linuxdeploy extras" in text or "Ensuring required typelibs" in text
    for typelib in REQUIRED_TYPELIBS:
        assert typelib in text, f"missing typelib seed {typelib} in {BUILD_SH}"
    for typelib in INDICATOR_TYPELIBS:
        assert typelib in text, f"missing indicator typelib seed {typelib}"
    assert "INDICATOR_TYPELIBS=" in text
    assert "indicator_found" in text
    assert "Need at least one of:" in text


# Typelibs the app never requests inside the AppImage, so the bundle need not
# seed them. libayatana-appindicator-glib needs a newer GLib than the bundle
# carries; tray_indicator.py and main.py skip it when running_from_appimage().
SKIPPED_IN_APPIMAGE = frozenset({"AyatanaAppIndicatorGlib-2.0"})


def test_typelibs_skipped_in_appimage_are_guarded_by_running_from_appimage():
    for module in ("ui/tray_indicator.py", "main.py"):
        text = (REPO_ROOT / "src" / "vocalinux" / module).read_text(encoding="utf-8")
        assert "AyatanaAppIndicatorGlib" in text
        assert "running_from_appimage()" in text, f"{module} must skip the glib indicator"


def test_running_from_appimage_follows_appdir(monkeypatch):
    from vocalinux.utils.host_process import running_from_appimage

    monkeypatch.delenv("APPDIR", raising=False)
    assert not running_from_appimage()
    monkeypatch.setenv("APPDIR", "/tmp/.mount_vocalinux")
    assert running_from_appimage()


def test_every_typelib_the_app_requires_is_seeded():
    """A required typelib the bundle does not seed sends GI to the host's search
    path — the openSUSE/Fedora breakage from #585."""
    seeded = BUILD_SH.read_text(encoding="utf-8")
    required = set()
    for path in (REPO_ROOT / "src" / "vocalinux").rglob("*.py"):
        for namespace, version in re.findall(
            r"require_version\(\s*[\"']([\w]+)[\"']\s*,\s*[\"']([\d.]+)[\"']", path.read_text()
        ):
            required.add(f"{namespace}-{version}")
    assert required, "no gi.require_version calls found; has the app stopped using GI?"
    missing = sorted(
        name for name in required if name not in seeded and name not in SKIPPED_IN_APPIMAGE
    )
    assert not missing, f"the app requires these typelibs; TYPELIBS does not seed them: {missing}"


def test_bundled_typelibs_come_with_the_library_they_load():
    """Ship a typelib without the library it dlopens and GI loads the host's
    copy against the bundle's older GLib. IBus did: on any host with GLib 2.76+
    the app died on `undefined symbol: g_task_set_static_name`. The build host
    cannot see it — its libraries match what it bundled."""
    text = BUILD_SH.read_text(encoding="utf-8")
    assert "libibus-1.0.so.5" in text, "the IBus typelib is seeded but its library is not bundled"
    assert "verify_typelib_libraries" in text
    assert "HOST_PROVIDED_LIBS" in text, (
        "the check needs its list of libraries the excludelist keeps on the host, "
        "or harfbuzz fails the build"
    )


def test_appimage_build_bundles_gi_runtime_libs():
    text = BUILD_SH.read_text()
    for lib in (
        "libappindicator3.so.1",
        "libayatana-appindicator3.so.1",
        "libdbusmenu-glib.so.4",
        "libdbusmenu-gtk3.so.4",
        "libnotify.so.4",
    ):
        assert lib in text, f"missing GI runtime lib {lib} in {BUILD_SH}"


def test_appimage_build_smokes_gi_without_host_typelibs():
    text = BUILD_SH.read_text()
    assert "smoke_gi_imports" in text
    assert "unshare --user --mount" in text


def test_appimage_build_checks_gi_after_linuxdeploy() -> None:
    """The GTK plugin must not silently remove gi or the path AppRun imports it from."""
    text = BUILD_SH.read_text(encoding="utf-8")
    deploy = text.index('"$TOOLDIR/linuxdeploy" --appdir')
    check = text.index("== Checking bundled PyGObject after linuxdeploy ==", deploy)
    smoke = text.index('smoke_gi_imports "$APPDIR"', check)
    between = text[check:smoke]

    assert 'GI_SITE="$APPDIR/usr/lib/python${PY_VER}/site-packages"' in between
    assert '"$GI_SITE/gi/__init__.py"' in between
    assert 'ln -sfn "python${PY_VER}" "$APPDIR/usr/lib/python3"' in between
    assert "'import gi; print(" in between
    assert "sys.path:" in text, "isolated GI failures should report where Python looked"


def test_appimage_build_rebuilds_pywhispercpp_with_vulkan():
    text = BUILD_SH.read_text()
    assert "GGML_VULKAN=1" in text
    assert "libggml-vulkan" in text
    assert "VOCALINUX_APPIMAGE_REQUIRE_VULKAN" in text
    assert "VOCALINUX_APPIMAGE_SKIP_VULKAN" in text
    assert "rebuild_pywhispercpp_vulkan" in text
    assert 'CC="${CC:-gcc}"' in text
    assert 'CXX="${CXX:-g++}"' in text


def test_pywhispercpp_is_pinned_once_and_the_pins_agree():
    """1.5.1 landed mid-review and broke both AppImage jobs with nothing in the
    repo changed. The bundle and the Vulkan rebuild install the same sdist, so
    install.sh and the lock export have to agree on which one."""
    installer = (REPO_ROOT / "install.sh").read_text(encoding="utf-8")
    declared = re.search(r'^PYWHISPERCPP_VERSION="([^"]+)"', installer, re.M)
    assert declared, "install.sh no longer declares the version build.sh reads"

    exported = _exported_versions(REQUIREMENTS / "vad.txt").get("pywhispercpp")
    assert exported == declared.group(1), (
        "install.sh and requirements/vad.txt pin different pywhispercpp releases; "
        "change pyproject.toml and run `just lock`"
    )

    build = BUILD_SH.read_text(encoding="utf-8")
    assert 'PYWHISPERCPP_VERSION="$(sed' in build, "the pin must come from install.sh"
    assert "--no-binary pywhispercpp" in build, "the Vulkan rebuild must build from source"


def test_every_download_goes_through_the_verifying_helper():
    """`continuous` and `master` move under us, and nothing noticed."""
    text = BUILD_SH.read_text(encoding="utf-8")
    assert (
        text.count("curl_retry -o") == 1
    ), "downloads must go through fetch_pinned, which checks the digest first"
    assert "/continuous/" not in text
    assert "linuxdeploy-plugin-gtk/master/" not in text

    pinned = set(_pins())
    for name in set(re.findall(r'fetch_pinned "([^"]+)"', text)):
        wanted = (
            [name.replace("$ARCH", arch) for arch in ("x86_64", "aarch64")]
            if "$ARCH" in name
            else [name]
        )
        for entry in wanted:
            assert entry in pinned, f"build.sh fetches '{entry}', which {PINS.name} does not pin"


def test_the_pins_are_digests_rather_than_names():
    for name, (kind, value, source) in _pins().items():
        if kind == "sha256":
            assert re.fullmatch(r"[0-9a-f]{64}", value), f"{name}: not a sha256"
            assert source.startswith("https://"), f"{name}: {source}"
            assert (
                "/continuous/" not in source and "/master/" not in source
            ), f"{name} points at a moving ref, so its digest is a coincidence"
        elif kind == "git":
            assert re.fullmatch(r"[0-9a-f]{40}", value), f"{name}: not a commit"
        elif kind == "docker":
            assert "@sha256:" in value, f"{name}: a tag is not a pin"
        elif kind == "version":
            assert re.fullmatch(r"\d+(\.\d+)+", value), f"{name}: {value}"
        else:
            raise AssertionError(f"{name}: unknown pin kind {kind!r}")


def test_the_appimage_is_built_in_the_pinned_base_image():
    """An AppImage cannot run on a glibc older than the one that built it, and
    ubuntu-latest (2.39) rules out Debian 12, Ubuntu 22.04 and RHEL 9 — which is
    what we shipped as the universal option."""
    for workflow in APPIMAGE_WORKFLOWS:
        text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
        assert (
            "packaging/appimage/build.sh" not in text
        ), f"{workflow} runs build.sh on the runner; go through docker-build.sh"
        assert "packaging/appimage/docker-build.sh" in text, workflow

    image = _pins()["base-image"][1]
    assert "22.04" in _pins()["base-image"][2], (
        "raising the base image raises the glibc floor and silently drops distros; "
        "if that is intended, update docs/INSTALL.md in the same change"
    )
    assert image.startswith("docker.io/library/ubuntu@sha256:")


def test_the_bundle_is_installed_from_the_lock():
    text = BUILD_SH.read_text(encoding="utf-8")
    assert "-m pip install" not in text, "pip resolves at build time; install from the exports"
    assert "--require-hashes" in text
    for export in ("requirements/vad.txt", "requirements/appimage.txt"):
        assert export in text, f"{export} is not what the bundle is built from"


def test_the_vad_export_still_covers_the_runtime_export():
    """build.sh installs vad.txt alone, on the assumption it carries everything
    runtime.txt does. Two resolutions that drift would ship a third one."""
    runtime = _exported_versions(REQUIREMENTS / "runtime.txt")
    vad = _exported_versions(REQUIREMENTS / "vad.txt")
    missing = {name: ver for name, ver in runtime.items() if vad.get(name) != ver}
    assert not missing, f"requirements/vad.txt no longer covers runtime.txt: {missing}"


def test_pygobject_stays_on_the_line_the_base_image_can_build():
    """3.52 moved to girepository-2.0 (glib 2.80+) and the base image has 2.72,
    so bumping this to the lock's version fails the build."""
    version = _exported_versions(REQUIREMENTS / "appimage.txt").get("pygobject")
    assert version, "requirements/appimage.txt no longer pins PyGObject"
    assert tuple(int(part) for part in version.split(".")[:2]) <= (3, 50), version


def test_vulkan_builds_against_pinned_headers_not_the_base_image_ones():
    """ggml-vulkan.cpp does not compile against the base image's headers
    (1.3.204): PipelineRobustnessCreateInfoEXT and friends are younger. Only the
    compile sees them — the bundle carries no loader."""
    assert "vulkan-headers" in _pins(), "the Vulkan headers are not pinned"
    assert "-DVulkan_INCLUDE_DIR=" in BUILD_SH.read_text(
        encoding="utf-8"
    ), "the rebuild does not point ggml at the pinned headers"


def test_vulkan_rebuild_does_not_borrow_the_builders_instruction_set() -> None:
    """GGML_NATIVE is ggml's default and puts -march=native on libggml-cpu, so
    the AppImage inherits whichever instruction set the CI runner has. A runner
    with AVX-512 ships a binary that SIGILLs on any CPU without it (#938), and
    the shared native cache then serves the same one to every later build.
    OFF alone is not the portable baseline either: while the native default is
    on, ggml turns every GGML_* SIMD option on, still compiling -mavx2 -mfma
    and dying on pre-Haswell CPUs (#957), so each option must be pinned off."""
    text = BUILD_SH.read_text(encoding="utf-8")
    command_lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    cmake_args = " ".join(re.findall(r'CMAKE_ARGS="([^"]*)"', "\n".join(command_lines)))
    for flag in PORTABLE_GGML_OPTIONS:
        assert f"-D{flag}=OFF" in cmake_args, (
            f"the Vulkan rebuild does not pin {flag} off; the AppImage runs on"
            " CPUs the runner's instruction set does not describe"
        )


def test_cpu_only_fallback_rebuilds_at_the_portable_baseline() -> None:
    """The PyPI pywhispercpp wheel is itself the AVX2+FMA build that SIGILLs on
    pre-Haswell CPUs (#957), so "keep the wheel" is no fallback: every CPU-only
    exit of the Vulkan path must rebuild the sdist at the baseline instead."""
    text = BUILD_SH.read_text(encoding="utf-8")
    assert "_compile_pywhispercpp_baseline" in text, (
        "no CPU-only baseline rebuild exists; the Vulkan fallbacks still keep" " the AVX2+FMA wheel"
    )
    command_lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    calls = sum("_compile_pywhispercpp_baseline" in line for line in command_lines)
    assert calls >= 3, (
        "expected the baseline rebuild on every CPU-only fallback path, found"
        f" only {calls - 1} call site(s)"
    )


def test_vulkan_shaders_get_the_compiler_the_base_image_lacks():
    """ggml demands glslc specifically, and Ubuntu 22.04 packages none."""
    text = BUILD_SH.read_text(encoding="utf-8")
    assert "ensure_glslc" in text
    assert "shaderc" in _pins()
    for workflow in APPIMAGE_WORKFLOWS:
        content = (WORKFLOWS / workflow).read_text(encoding="utf-8")
        assert (
            "vocalinux-appimage" in content
        ), f"{workflow} does not cache the built glslc; every run rebuilds it"


def _boot_matrix() -> list:
    """The distros the boot job runs the finished AppImage on."""
    workflow = (WORKFLOWS / "unified-pipeline.yml").read_text(encoding="utf-8")
    block = re.search(r"\n        distro:\n((?:\s+- \S+\n)+)", workflow)
    assert block, "unified-pipeline.yml has no boot-test distro matrix"
    return re.findall(r"- (\S+)", block.group(1))


def test_the_boot_matrix_covers_both_ends_of_the_range():
    """Built on 22.04, the AppImage can fail in either direction.

    Too new a glibc and the old distros cannot start it; too old a GLib and the
    new distros' own binaries break when the app spawns them. Both #743
    regressions were the second kind, and only a new distro shows them.
    """
    distros = _boot_matrix()
    assert any(
        distro.startswith(("debian:12", "ubuntu:22.04")) for distro in distros
    ), f"nothing older than the build image in {distros}"
    assert any(
        distro.startswith(("archlinux", "opensuse", "fedora")) for distro in distros
    ), f"nothing newer than the build image in {distros}"


def test_boot_test_has_a_package_recipe_for_every_distro_it_runs_on():
    """A matrix entry the script cannot install prerequisites for fails late."""
    script = BOOT_TEST_SH.read_text(encoding="utf-8")
    case_block = re.search(r"case \"\$\{ID\}.*?esac", script, re.S)
    assert case_block, "boot-test.sh no longer dispatches on the distro"

    missing = []
    for distro in _boot_matrix():
        family = next(
            (token for prefix, token in BOOT_FAMILIES.items() if distro.startswith(prefix)),
            None,
        )
        if family is None or family not in case_block.group(0):
            missing.append(distro)
    assert not missing, f"boot-test.sh installs nothing for: {missing}"


def test_setuptools_packages_cover_every_python_subpackage():
    """AppImage and Flatpak install the wheel built from an explicit packages
    list. A new subpackage left off that list boots fine from a source tree and
    dies in the bundle with ModuleNotFoundError (#774).
    """
    declared = set(
        tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["tool"]["setuptools"]["packages"]
    )
    src_root = REPO_ROOT / "src" / "vocalinux"
    discovered = {
        (
            "vocalinux"
            if init.parent == src_root
            else "vocalinux." + ".".join(init.parent.relative_to(src_root).parts)
        )
        for init in src_root.rglob("__init__.py")
        if "__pycache__" not in init.parts
    }
    missing = sorted(discovered - declared)
    assert not missing, f"add these to tool.setuptools.packages in pyproject.toml: {missing}"


def test_vulkan_rebuild_gets_the_spirv_headers_the_base_image_lacks():
    """pywhispercpp 1.5.1's ggml-vulkan calls find_package(SPIRV-Headers CONFIG
    REQUIRED); Ubuntu 22.04 has no such package, so without the pin the Vulkan
    rebuild fails at configure time (and CI refuses the CPU-only fallback)."""
    kind, commit, _ = _pins().get("spirv-headers", ("", "", ""))
    assert kind == "git" and re.fullmatch(r"[0-9a-f]{40}", commit), "SPIRV-Headers is not pinned"
    text = BUILD_SH.read_text(encoding="utf-8")
    assert "checkout_pinned spirv-headers" in text
    cmake_args = " ".join(re.findall(r'CMAKE_ARGS="([^"]*)"', text))
    assert (
        "-DCMAKE_PREFIX_PATH=$SPIRV_HEADERS_PREFIX" in cmake_args
    ), "the pywhispercpp rebuild does not point CMake at the pinned SPIRV-Headers"
    assert 'CPLUS_INCLUDE_PATH="${SPIRV_HEADERS_PREFIX:+$SPIRV_HEADERS_PREFIX/include' in text, (
        "ggml-vulkan never links SPIRV-Headers' target; without the include path"
        " spirv.hpp is not found and the compile fails on 'spv'"
    )


def _bash_function(text: str, name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S)
    assert match, f"{name} not found in build.sh"
    return match.group(0)


#: Stand-ins for the network and compiler: checkout_pinned only makes the tree,
#: cmake --install writes the config under the configured prefix, and
#: uv_install records the environment the pywhispercpp build would see.
_SPIRV_STUBS = r"""
set -eu
WORKDIR="$1"; REPO_ROOT="$2"; PORTABLE_GGML_CMAKE_ARGS=-DGGML_NATIVE=OFF
checkout_pinned() {
  echo "checkout $1" >>"$WORKDIR/log"
  mkdir -p "$2/include/vulkan"
  echo '#define VK_HEADER_VERSION 357' >"$2/include/vulkan/vulkan_core.h"
}
cmake() {
  local build="" prefix=""
  if [ "$1" = --install ]; then
    prefix="$(cat "$2/prefix")"
    mkdir -p "$prefix/share/cmake/SPIRV-Headers" "$prefix/include/spirv"
    touch "$prefix/share/cmake/SPIRV-Headers/SPIRV-HeadersConfig.cmake"
    return
  fi
  while [ $# -gt 0 ]; do
    case "$1" in
      -B) build="$2"; shift ;;
      -DCMAKE_INSTALL_PREFIX=*) prefix="${1#-DCMAKE_INSTALL_PREFIX=}" ;;
    esac
    shift
  done
  mkdir -p "$build"
  printf '%s' "$prefix" >"$build/prefix"
}
uv_install() {
  printf 'CMAKE_ARGS=%s\nCPLUS_INCLUDE_PATH=%s\n' "$CMAKE_ARGS" "$CPLUS_INCLUDE_PATH" >>"$WORKDIR/log"
}
"""


def test_installed_spirv_headers_reach_the_pywhispercpp_build(tmp_path):
    """Run the real ensure_vulkan_headers/_install_pinned_pywhispercpp against
    stubs: the prefix CMake is pointed at must hold the installed config, its
    include dir must be on the compiler path next to the caller's, and a second
    ensure must reuse the install."""
    text = BUILD_SH.read_text(encoding="utf-8")
    script = (
        _SPIRV_STUBS
        + _bash_function(text, "ensure_vulkan_headers")
        + _bash_function(text, "_install_pinned_pywhispercpp")
        + "ensure_vulkan_headers\nensure_vulkan_headers\n"
        + 'CPLUS_INCLUDE_PATH=/caller/include GGML_VULKAN=1 _install_pinned_pywhispercpp "$WORKDIR/pip.log"\n'
    )
    result = subprocess.run(
        ["bash", "-c", script, "bash", str(tmp_path), str(REPO_ROOT)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    log = (tmp_path / "log").read_text(encoding="utf-8").splitlines()
    assert log.count("checkout spirv-headers") == 1, log
    (cmake_args,) = [line for line in log if line.startswith("CMAKE_ARGS=")]
    prefixes = re.findall(r"-DCMAKE_PREFIX_PATH=(\S+)", cmake_args)
    assert prefixes, cmake_args
    assert Path(prefixes[0], "share/cmake/SPIRV-Headers/SPIRV-HeadersConfig.cmake").is_file()
    assert f"CPLUS_INCLUDE_PATH={prefixes[0]}/include:/caller/include" in log


@pytest.mark.parametrize("caller", ["/caller/include", ""])
def test_cpu_baseline_build_keeps_the_callers_include_path(tmp_path, caller):
    """Without SPIRV_HEADERS_PREFIX (the CPU fallback) the caller's path passes
    through untouched: an empty element would put the cwd on GCC's path."""
    text = BUILD_SH.read_text(encoding="utf-8")
    script = (
        _SPIRV_STUBS
        + _bash_function(text, "_install_pinned_pywhispercpp")
        + f'CPLUS_INCLUDE_PATH="{caller}" _install_pinned_pywhispercpp "$WORKDIR/pip.log"\n'
    )
    result = subprocess.run(
        ["bash", "-c", script, "bash", str(tmp_path), str(REPO_ROOT)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    log = (tmp_path / "log").read_text(encoding="utf-8").splitlines()
    assert f"CPLUS_INCLUDE_PATH={caller}" in log, log


def test_spirv_headers_pin_is_the_khronos_repository():
    """A digest from another Khronos repo still looks like a valid git pin."""
    assert _pins()["spirv-headers"][2] == "https://github.com/KhronosGroup/SPIRV-Headers.git"
