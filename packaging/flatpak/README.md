# Vocalinux Flatpak Packaging

Manifest and AppStream metadata for building Vocalinux as a Flatpak.

## VocaHQ remote (auto-update)

The recommended install is the self-hosted VocaHQ OSTree remote — the
Homebrew-tap analogue — which `release.yml` signs and publishes to
`VocaHQ/vocalinux-flatpak` (GitHub Pages) on every stable `v*` tag:

```bash
flatpak install https://vocahq.github.io/vocalinux-flatpak/com.vocalinux.Vocalinux.flatpakref
flatpak update   # each new release arrives here
```

The `.flatpakref` adds the `vocahq` remote and resolves the GNOME runtime
through Flathub via `RuntimeRepo=` — the manual equivalent is `remote-add`
for `flathub` then `vocahq`, then `flatpak install vocahq
com.vocalinux.Vocalinux`. Only the app is ours; `org.gnome.Platform//50`
still comes from Flathub. One-time repo/key setup:
[docs/FLATPAK_REMOTE.md](../../docs/FLATPAK_REMOTE.md).

## GitHub Release bundles

Each `v*` GitHub Release attaches `Vocalinux-<version>-x86_64.flatpak` and
`Vocalinux-<version>-aarch64.flatpak` as a no-remote fallback:

```bash
# once: Flathub remote + GNOME runtime (the app itself is not on Flathub)
flatpak remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install flathub org.gnome.Platform//50

flatpak install --user ./Vocalinux-<version>-x86_64.flatpak
flatpak run com.vocalinux.Vocalinux
```

Bundles do **not** auto-update — the VocaHQ remote above is the path for
that. Vocalinux is **not on Flathub** (submission
[flathub/flathub#9368](https://github.com/flathub/flathub/pull/9368) closed on
policy grounds; we are not re-submitting). Local `flatpak-builder` remains for
contributors (below).

## Current Scope

The manifest ships the default `whisper_cpp` engine, the Parakeet engine
(`sherpa-onnx`, #1032) and Silero VAD (`onnxruntime`). Parakeet's
`sherpa-onnx-core` wheel bundles its own `libonnxruntime.so`, separate from the
`onnxruntime` package Silero VAD uses, as it does in a `pip`/`install.sh`
install. OpenAI Whisper, faster-whisper and VOSK are not shipped.

Global keyboard shortcuts use **evdev** (`/dev/input`) on Wayland and
XWayland. On native X11, they use the X11 **pynput** listener through
`--socket=x11`. GNOME X11 prefers evdev and falls back to pynput when
`/dev/input` cannot be read.
Text injection prefers the **RemoteDesktop portal**
(`org.freedesktop.portal.RemoteDesktop` `NotifyKeyboardKeysym` sends keysyms,
so non-US layouts work) and falls back to **wl-copy** + **ydotool Ctrl+V**
(instant paste into native Wayland apps) when the portal is unavailable.
Character-by-character `ydotool type` is only a fallback. `xdotool` remains
for pure X11/XWayland clients.

Permissions: `--socket=wayland` (clipboard), `--socket=x11` (xdotool fallback),
`--device=all` (evdev hotkeys + uinput for the ydotool fallback; Flatpak has
no narrower uinput flag).

## System audio (PipeWire socket)

**Settings → Audio → Input Device** lists each output as "System audio: …" next to the
microphones, so you can dictate from whatever is playing. It uses the runtime's
own `pw-dump` (to list outputs) and `pw-record` (to record an output's
monitor), which need the PipeWire socket. `--socket=pulseaudio` alone does not
share it, so the manifest also grants `--filesystem=xdg-run/pipewire-0`.

That socket gives the app direct access to the PipeWire graph, not only audio:
depending on the host's WirePlumber policy it can see and open other nodes, including
camera and screen-cast video, without going through a portal. It is a standing
permission of the installed app, not a portal prompt granted per session. To
revoke it:

```bash
flatpak override --user --nofilesystem=xdg-run/pipewire-0 com.vocalinux.Vocalinux
```

Without the socket, microphones keep working through `--socket=pulseaudio`;
the "System audio" entries disappear, friendly ALSA names may be missing, and
the log warns that `pw-dump` could not connect. `flatpak override --user --reset com.vocalinux.Vocalinux`
restores the manifest's permissions (it drops every user override for the app).

## Running without device access

To disable device access while keeping GPU support for Vulkan whisper.cpp, run:

```bash
flatpak override --user --nodevice=all --device=dri com.vocalinux.Vocalinux
```

On native X11, hotkeys still work through the X11 listener, except on GNOME X11,
where mutter never passes physical keys to that listener (#954), so it needs
`/dev/input` like Wayland. On Wayland, the built-in hotkey needs `/dev/input`: grant `--device=input` on Flatpak 1.15.6 or
newer, or `--device=all` on older versions. If `/dev/input` is unavailable,
enable **Settings → Shortcuts → External Activation (Desktop Shortcut)** and
bind a desktop shortcut to:

```bash
gdbus call --session --dest com.vocalinux.Vocalinux --object-path /com/vocalinux/Vocalinux --method com.vocalinux.Vocalinux.Toggle
```

Use toggle mode for this shortcut. A desktop shortcut only sends a key press,
so it cannot support push-to-talk. Running
`flatpak run com.vocalinux.Vocalinux --toggle` also works, but starts a sandbox
on each press. The host `gdbus` command is immediate and does not start another
sandbox.

Without `/dev/uinput`, the ydotool injection fallback is unavailable. The
RemoteDesktop portal and xdotool fallbacks remain available.

## Local Build

```bash
# one-time runtime/SDK
flatpak install flathub org.gnome.Platform//50 org.gnome.Sdk//50

# from repo root — add flags as needed:
#   --user --install     install for the current user
#   --repo=repo          export a local repo (then bundle or lint)
#   --compose-url-policy=full --mirror-screenshots-url=https://dl.flathub.org/media
flatpak-builder --force-clean build-dir packaging/flatpak/com.vocalinux.Vocalinux.yml

flatpak run com.vocalinux.Vocalinux --debug

# single-file bundle (after a --repo=repo build)
flatpak build-bundle repo vocalinux.flatpak com.vocalinux.Vocalinux
# elsewhere: flatpak install --user vocalinux.flatpak
```

Lint (needs `org.flatpak.Builder`):

```bash
flatpak run --command=flatpak-builder-lint org.flatpak.Builder manifest packaging/flatpak/com.vocalinux.Vocalinux.yml
flatpak run --command=flatpak-builder-lint org.flatpak.Builder builddir build-dir
flatpak run --command=flatpak-builder-lint org.flatpak.Builder repo repo   # if you used --repo=repo
```

Prefer `flatpak run` after `--install` for GUI testing. On GNOME runtimes with
glycin loaders, `flatpak-builder --run` can fail to load themed SVG icons for an
uninstalled stable app ID; it is still fine for non-GUI smokes:

```bash
flatpak-builder --run build-dir packaging/flatpak/com.vocalinux.Vocalinux.yml \
  python3 -c 'from pywhispercpp.model import Model; print("pywhispercpp ok")'
```

## Python Dependencies

`python3-dependencies.yaml` is generated from `requirements/vad.txt` and
`requirements/parakeet.txt`, the hash-pinned exports `just lock` writes out of
`uv.lock`. Together they cover the runtime dependencies plus the `[vad]` and
`[parakeet]` extras. Refresh it whenever the dependency set changes:

```bash
just flatpak-deps        # rewrite the manifest (needs PyPI)
just flatpak-deps-check  # report drift, change nothing
```

`just lock` runs the first of those itself, so a normal dependency change needs
no extra step.

The script resolves each package's URL by looking up the digest uv already
recorded, so the bytes this build downloads are the bytes in `uv.lock`, not
merely the same version number. It takes a universal wheel where one exists and
the sdist otherwise. `onnxruntime` and `sherpa-onnx-core` have no sdist, and
`sherpa-onnx`'s sdist builds its native libraries with CMake, so all three come
as binary wheels selected separately for each Flatpak architecture. The
CPython-ABI wheels (`onnxruntime`, `sherpa-onnx`) are pinned to GNOME 50's
Python version; `sherpa-onnx-core` is `py3-none`.

This replaced a `flatpak-pip-generator` invocation whose package list was typed
out on the command line. Nothing regenerated it and no test compared it to
anything, so it drifted: by 2026-09-10 ten of its fifteen shared packages were
behind the lock, `pydub` and `lxml` were still built four months after #705
deleted them for having no imports, and pywhispercpp sat at 1.4.1 under the
project's own `>=1.5.0`. The project is installed here with
`pip3 install --no-deps`, so nothing inside the build could notice.
`tests/test_flatpak_packaging.py` is what notices now, and it runs offline.

Two things in that file are hand-written and the script preserves them, because
no generator produces them: pywhispercpp's Vulkan build, which injects a version
into `setup.py` (the sdist ships no `version.txt`, `setup()` takes no `version=`
argument, and setuptools-scm has no git tree to read in the sandbox), and the
symlinking of whisper.cpp's shared libraries onto the loader path.

`python3-build-dependencies.yaml` is a small hand-maintained helper so
`--no-build-isolation` builds can import `mesonpy` before NumPy is built.

## Channel: VocaHQ remote + GitHub Releases, not Flathub

Flathub is **not pursued**. The submission,
[flathub/flathub#9368](https://github.com/flathub/flathub/pull/9368), was closed
on 2026-07-23 on policy grounds. See
[#167](https://github.com/VocaHQ/vocalinux/issues/167) for the channel decision,
[#784](https://github.com/VocaHQ/vocalinux/issues/784) for release bundles, and
[#785](https://github.com/VocaHQ/vocalinux/issues/785) for the self-hosted
remote. Do not re-submit. The `vocahq` remote, local builds, and GitHub
Release `.flatpak` assets are the supported paths.

## Manifest Details

- Runtime / SDK: `org.gnome.Platform//50`, `org.gnome.Sdk//50`
- Mic: `--socket=pulseaudio` · GPU: `--device=dri` · models: `--share=network`
- System audio: `--filesystem=xdg-run/pipewire-0` (full PipeWire graph; see above for scope and how to revoke)
- Input: `--device=all` for evdev hotkeys on Wayland/XWayland and the ydotool/`uinput` fallback; native X11 hotkeys use pynput through `--socket=x11`
- Injection: RemoteDesktop portal first; packaged `wl-copy`, `ydotool`/`ydotoold`, plus `xdotool`/`xsel` fallback
- Display: `--socket=wayland` (clipboard) and `--socket=x11` (xdotool fallback)
- IBus: `--talk-name=org.freedesktop.IBus`
- Tray: `--talk-name=org.kde.StatusNotifierWatcher`

Config and models use Flatpak XDG dirs under `~/.var/app/com.vocalinux.Vocalinux/`.
