# Third-Party Notices & Attribution

This project (`okww-stealth` / `DisplayHelper` overlay) is a derivative modification and runtime-patch overlay built for [ok-oldking/ok-wuthering-waves](https://github.com/ok-oldking/ok-wuthering-waves) (and the `ok-script` framework).

## Upstream License

- **Upstream Project**: `ok-wuthering-waves`
- **Copyright**: `ok-oldking` and contributors
- **License**: GNU Affero General Public License v3.0 (`AGPL-3.0`), see [LICENSE.txt](LICENSE.txt).

In accordance with `AGPL-3.0`, all modifications and overlay components in this repository are licensed under `AGPL-3.0`, and full corresponding source code is provided.

## Summary of Overlay Modifications

- **Non-invasive Runtime Patching (`patch/`, `stealth_main.py`)**: Replaces direct edits to upstream `config.py` / `main.py` with runtime hooks so upstream updates can be applied cleanly.
- **Stealth & Identity Camouflage (`patch/mask_identity.py`, `patch/scrub_strings.py`, `patch/log_noise.py`, `patch/reshade.py`)**: Neutralizes process/window titles, overlay class names, telemetry/update checks, and runtime artifacts.
- **Capture & Input Layer (`patch/capture_dxcam.py`, `patch/input_hid.py`, `patch/humanize.py`, `patch/arduino_hid/`)**: Adds DXGI/DesktopBitBlt/WGC capture fallback, SendInput/HID hardware input abstraction, and humanization timing/jitter.
- **Launcher, Updater & Tooling (`launcher.py`, `patch/updater.py`, `patch/selfcheck.py`, `patch/audit.py`, `tools/`)**: Provides a neutral PySide6 control console, archive-based upstream sync with automatic self-check & rollback, and portable packaging.
