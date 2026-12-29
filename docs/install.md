# Installation

AvialSync installs in one of two ways, and both are self-contained.

**`pip install avialsync` is the recommended route.** It brings its own video decoder, so there is
nothing to install afterwards on any platform, and it starts without the one-time OS security
approval that unsigned desktop downloads ask for on first launch.

Choose a desktop installer instead if you would rather not manage a Python environment. It is a
single download, needs no Python of your own, and installs without an administrator password.

Linux users should read [one note about Linux](#one-note-about-linux) either way.

## Install with pip (recommended)

AvialSync supports Python 3.11 and 3.12. Install it into an environment of its own — a conda env or
a virtualenv — rather than into a shared system Python:

```bash
conda create -n avialsync python=3.12 -y
conda activate avialsync
python -m pip install avialsync
avialsync
```

Use `python -m pip`, not a bare `pip`. A bare `pip` can be a different environment's copy that is
still first on `PATH`, which installs the package somewhere the `python` you are about to run will
not look.

That is the whole installation. Video decoding, proxy generation, and clip export all run inside the
Python packages `pip` installs, so there is no second step and no system package manager involved.

**Next:** run `avialsync demo`. It generates and opens a complete sample session — four calibrated
camera angles in a `2 × 2` grid, an 11-rung horizontal ladder prop, 3D and editable 2D pose
tracking, and six sensor and ephys traces — with an 11-callout **Welcome to Demo Mode** workspace
guide so you can confirm the install works before pointing it at your own recordings. See
[Check the installation](#check-the-installation) below. **Help → Diagnostics** reports what was
found if you want to see it directly.

### One note about Linux

Linux only, and it is not about video. AvialSync's user interface is built on Qt, which needs a few
graphics libraries from the system — `libgl1`, `libxkbcommon`, and the usual X11/xcb set.

**Every ordinary Linux desktop already has these**, because anything with a graphical session does.
You will only hit this on a minimal install: a bare Docker image, a headless server, or a stripped
CI container. The symptom is a Qt error at launch mentioning `libGL.so.1` or an `xcb` plugin, not a
video problem.

What you need depends on whether you want a window:

```bash
# A normal graphical session (Debian/Ubuntu)
sudo apt install libgl1 libxkbcommon-x11-0 libxcb-cursor0

# Headless only — batch export or scripting under QT_QPA_PLATFORM=offscreen
sudo apt install libegl1
```

On Fedora: `sudo dnf install mesa-libGL libxkbcommon-x11 xcb-util-cursor`. On Arch:
`sudo pacman -S libglvnd libxkbcommon-x11 xcb-util-cursor`.

The headless list is the smaller one deliberately: it is what this project's own CI installs to run
the entire test suite on a bare `ubuntu-24.04` image.

This is a requirement of Qt itself and applies to every Python GUI application built on it. It
cannot be bundled away — `libGL` is tied to your GPU driver, so a shipped copy would break
acceleration or fail against a different driver stack, which is why AppImages exclude it too.
Windows and macOS have no equivalent: there, `pip install avialsync` really is the only step.

### Windows

Windows needs nothing beyond `pip`, but there is one Windows-only precaution about where `pip` puts
things. Neither step needs administrator rights.

#### 1. Create the environment

```powershell
conda create -n avialsync python=3.12 -y
conda activate avialsync
python -m pip install avialsync
```

#### 2. Keep per-user packages out of the environment

This step is not optional on Windows, and skipping it produces a crash that looks like a bug in
AvialSync. A conda environment is not a virtualenv: it still reads your **per-user** site-packages
directory, `%APPDATA%\Python\Python312\site-packages`, and it reads it *before* the environment's
own packages. Anything an earlier `pip install --user` left there wins over what you just
installed. The usual casualty is a `quantities` too old for the environment's NumPy, which makes
`import neo` fail and takes AvialSync's ephys support with it — see
[a startup error naming numpy or quantities](troubleshooting.md#a-startup-error-naming-numpy-or-quantities).

Set this once, then open a new terminal:

```powershell
setx PYTHONNOUSERSITE 1
```

To confirm the environment is clean, check that nothing AvialSync imports resolves outside it:

```powershell
python -c "import neo, quantities, numpy; print(neo.__file__); print(quantities.__file__)"
```

Both paths must sit under `...\.conda\envs\avialsync\`. If either names `AppData\Roaming\Python`,
the per-user directory is still shadowing the environment; `PYTHONNOUSERSITE` fixes the current
environment, and deleting `%APPDATA%\Python\Python312` fixes it everywhere.

#### 3. Run it

```powershell
avialsync
```

There is no third install step. Earlier versions required a `libmpv-2.dll` downloaded by hand from
SourceForge plus a separate FFmpeg and an `AVIALSYNC_MEDIA_ROOT` environment variable; none of that
is needed any more, and you can delete `AVIALSYNC_MEDIA_ROOT` if you set it previously.

## Desktop installers

An alternative to `pip` for anyone who would rather not manage a Python environment. Download the
artifact for your platform from the
[GitHub Releases page](https://github.com/anzalks/avialsync/releases):

| Platform | File | Install |
|---|---|---|
| Windows | `AvialSync-Setup.exe` | Run the installer |
| macOS | `AvialSync.dmg` | Open it and drag **AvialSync** to Applications |
| Linux | `AvialSync.AppImage` | `chmod +x AvialSync.AppImage`, then run it |

Each bundles everything it needs, including the video decoder. The AppImage is portable and needs no
system-wide installation. Then open **AvialSync** like any other desktop application.

These require no Python of your own, which is the reason to prefer them. Because AvialSync is
distributed directly from GitHub Releases as an open-source build (rather than through the Apple App
Store or Microsoft Store), the installers are unsigned and ask for a one-time OS security approval on
first launch — see below.

### None of them need administrator rights

On a managed lab or institute machine you often cannot supply an administrator password. No
installer requires one:

- **Windows:** `AvialSync-Setup.exe` asks whether to install for you only or for all users, and
  defaults to *for you only*. That choice installs under
  `%LOCALAPPDATA%\Programs\AvialSync` with a Start Menu entry for your account and never prompts
  for elevation. Choose *for all users* only if you have the password and want it shared.
- **macOS:** dragging **AvialSync** to `~/Applications` instead of `/Applications` works the same
  way.
- **Linux:** the AppImage is already a plain file you run from anywhere you can write.

  One exception worth knowing, because it is the only place this claim can
  break: an AppImage mounts itself using FUSE 2, and distributions that ship
  only FUSE 3 need `libfuse2` installed — which *does* need admin. You do not
  have to install it. Run the image with `--appimage-extract-and-run` instead,
  which unpacks to a temporary directory and needs no privileges at all:

  ```bash
  ./AvialSync.AppImage --appimage-extract-and-run
  ```

The `pip` install below is also entirely per-user.

### First-launch security warnings

AvialSync desktop installers are distributed directly as unsigned open-source builds (outside the
Apple App Store and Microsoft Store), so your operating system asks you to approve the download once
on the first launch. Every launch after that opens normally:

- **macOS (15 Sequoia and newer):** double-click **AvialSync** once and click **Done** (*not* Move to
  Trash) on the *"Apple could not verify AvialSync"* prompt, then open **System Settings → Privacy &
  Security**, scroll down to **Security**, click **Open Anyway**, and confirm with Touch ID or your
  password. (On macOS 14 and earlier, right-click **AvialSync** and choose **Open**.) Alternatively,
  clear the download quarantine attribute directly in Terminal:
  `xattr -dr com.apple.quarantine /Applications/AvialSync.app` (or `~/Applications/AvialSync.app`).
- **Windows:** in the Microsoft Defender SmartScreen prompt (*"Windows protected your PC"*), click
  **More info**, then click **Run anyway**.
- **Linux:** mark the downloaded file executable once (`chmod +x AvialSync.AppImage`) or enable
  *Allow executing file as program* in your file manager's properties, then run it.

### Support boundaries

Two installers have a deliberate boundary. Use the pip install above if you fall outside one:

| Installer | Requires | Otherwise |
|---|---|---|
| `AvialSync.dmg` | Apple silicon | Intel Macs: `pip install avialsync` |
| `AvialSync.AppImage` | glibc 2.39 or newer (Ubuntu 24.04+, Fedora 40+) | Debian 12, Ubuntu 22.04: `pip install avialsync` |

The AppImage also needs FUSE 2 to mount itself. Without it, run
`./AvialSync.AppImage --appimage-extract-and-run`.

## Check the installation

```bash
avialsync --version
avialsync demo
```

`avialsync --version` (`-V`) prints the installed version. `avialsync demo` generates and opens a
four-camera calibrated horizontal-ladder session with editable 2D tracking, 3D pose, and six sensor
and ephys channels so you can confirm video, plots, and synchronization work before adding your own
recordings. `avialsync open <path>` opens a `.avv` session or recording folder directly, and
`avialsync plugin-check` lists active loaders, session scanners, and video analyzers. **Help →
Diagnostics** shows what the decoder reported.

Running from a Git checkout instead? See
[development setup](technical/development.md).
