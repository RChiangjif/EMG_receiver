# WSL Live Development and Reference Layout Design

## Goal

Make the EMG Receiver development workflow a one-command-per-session experience
without moving Bluetooth or camera access into Docker. Separate historical EXG and
firmware sources from the active Python application so reference material cannot be
mistaken for maintained or buildable product code.

Success means a developer runs `make dev` once in WSL, edits receiver or web files,
and sees the server and browser reload automatically. The active application remains
under `src/emg_receiver/`. No Docker or firmware build path remains in the project.

## Code ownership boundary

The repository has two explicit areas:

- `src/emg_receiver/` is the maintained application. Its code is installed, run, and
  covered by the project test suite.
- `reference/` contains historical material that may be read to understand protocol
  or device behavior but is never imported, built, executed, or discovered as tests.

`reference/README.md` documents this boundary and warns against copying fixes into
the reference trees instead of implementing them in the maintained application.

The existing ignored `EMG_firmware_source_code/` directory moves to
`reference/firmware/`. It remains ignored because it is a large vendor/application
source archive and is not part of the distributable repository.

The historical `exg_program/` tree is restored from the revision immediately before
its removal in commit `ce2f11c` and placed at `reference/exg_program/`. It remains
tracked as a small, project-owned historical implementation. Its original contents
are preserved rather than modernized.

The historical `exg_program2/` tree is also restored from the revision immediately
before its removal in commit `1ae9ac2` and placed at `reference/exg_program2/`. It is
tracked and preserved unchanged alongside `exg_program/`. Neither historical tree is
installed as a package or included in active test discovery.

## Development runtime

The development runtime stays native to WSL:

1. `make dev` runs the existing USBIP attachment helper once.
2. It starts `emg_receiver.cli serve` with browser opening and development reload
   enabled.
3. Uvicorn watches the application Python, HTML, CSS, JavaScript, and YAML files.
4. A source change stops the current application lifespan cleanly and starts a new
   server process.
5. The existing browser connection retries after the server restart. A development
   instance token in the state snapshot tells the page that a new process is active,
   and the page reloads once to fetch current static assets.

Bluetooth, USBIP, and `/dev/video0` remain owned by the WSL-native Python process.
Docker is not involved in device access or application startup.

`make run` remains available as the stable, non-watching launch path. The old
`make run-wsl` target is removed so there is one documented development entry point.
`make attach-usb` remains an implementation target used by `make dev` and an
independent recovery command when a device must be reattached.

## Reload configuration

The CLI gains a `--reload` option on the `serve` command. Normal launch behavior is
unchanged when the flag is absent.

Uvicorn reload requires an import-string application factory. The CLI therefore
exports a narrowly scoped development factory whose inputs are passed through
private `EMG_RECEIVER_DEV_*` environment variables set by the reload parent process.
These variables carry the resolved config path, sessions directory, device-name
override, and auto-connect setting. The factory constructs the same
`RuntimeServices` and FastAPI application used by normal launch; it is not a second
application stack.

Each reload child creates a new opaque instance token. `RuntimeServices.snapshot()`
includes this token only in reload mode. The browser stores the first token and, when
a later state snapshot has a different token, calls `window.location.reload()`.
Normal runs expose no token and never trigger this behavior.

The browser-open timer belongs to the parent CLI process, so code reloads do not open
additional tabs.

## Shutdown and errors

The existing FastAPI lifespan remains responsible for stopping plugins, disconnecting
the receiver, and finalizing an active session. Editing code while recording therefore
interrupts and finalizes that recording before reload; the README warns developers not
to edit code during a recording they intend to keep uninterrupted.

USB attachment happens before the reload supervisor starts. A failed attachment stops
`make dev` immediately with the existing actionable error. It is not repeated on every
source edit or server restart.

Invalid reload configuration fails during child startup and is shown in the Uvicorn
console. The supervisor remains responsible for later retries after another edit.

## Legacy removal

Remove the mistakenly introduced firmware development subsystem:

- `firmware/`
- `docker/`
- `compose.yaml`
- `.dockerignore`
- `tools/firmware_build.py` and its package scaffold
- firmware build, inventory, and container tests
- the cross-platform firmware watch design and implementation plan
- generated `.firmware-build/` and `build/firmware/` outputs
- README instructions and `.gitignore` entries that describe firmware builds

Protocol documentation that cites observations from archived firmware remains valid.
Receiver, waveform, time-sync, plugin, recording, and web changes already in the
working tree are outside this cleanup and must be preserved.

## Documentation

The README presents `make dev` as the WSL development command and explains that it is
run once per development session. It states that subsequent source edits restart the
server and reload the browser automatically. It retains the stable `make run` command
for non-development operation.

The README also links to `reference/README.md` and states that the reference trees are
not build inputs. Docker and firmware build instructions are removed.

## Verification

Automated checks cover:

- CLI parsing and normal versus reload launch behavior.
- Reload factory reconstruction of the configured application.
- Development instance tokens appearing only in reload mode.
- Browser reload on token change without reload loops.
- `make dev` attaching USB once and selecting CLI reload mode.
- Absence of firmware build and Docker references from active workflows.
- Reference layout and the documented active/reference boundary.
- The existing Python and JavaScript suites after obsolete firmware tests are removed.

A final repository search verifies that active code and tests do not import or build
anything under `reference/`, and that `run-wsl`, `firmware-watch`, and
`firmware-build` no longer appear in current operator documentation or executable
configuration.

## Out of scope

- Running the receiver, Bluetooth, camera, or web application in Docker.
- Building, flashing, modifying, or testing firmware.
- Production process supervision or automatic startup when WSL/Windows starts.
- Preserving a recording across an application code reload.
