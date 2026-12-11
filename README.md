# dd-plugin: Dragons Den for Klipper

Klipper plugin for the **Dragons Den** automated hotend changer (v0.0.1).

Dragons Den swaps **hotends**, not whole toolheads. One extruder stepper stays on the toolhead and feeds every hotend `T0`..`Tn`. Each hotend has its own nozzle, heater, thermistor and hotend fan, and parks in a dock on a front-mounted dock bar.

- **Tool changes** `T0`..`Tn` with dock/undock kinematics, per-hotend XYZ offsets, heater handoff, pressure advance and retraction
- **Guided calibration** of dock positions and tool offsets: eddy probe, calibration ball (sexball), USB camera or paper test
- **Native wizards:** they run as Klipper action prompts, so they work in Mainsail and Fluidd
- **Optional sensors:** toolhead and per-dock sensors detect the attached hotend (also when swapped by hand), check every dock and pickup, and pause a print when a hotend is lost
- **Control panel** in Mainsail's sidebar: a dashboard of movable, resizable cards for tool control, sensors, calibration and the camera view, plus a Settings drawer with per-hotend tabs (heater, fan, PID, dock, offset, color)
- **One config file**, `dragons-den/dragonsnest.cfg`, holds every hotend's hardware and calibration; the plugin writes results there in place

> **Status:** v0.0.1 has been tested against mocked Klipper objects only, not on a printer yet. Run the first tool changes slowly and keep a hand near the power switch.

**Full documentation:** [documentation/README.md](documentation/README.md). It covers configuration examples, sensors, the panel guide with screenshots, calibration, every option and command, and troubleshooting.

![Dragons Den panel](documentation/images/card-attached-tool.png)

## How a tool change works

The extruder stays on the toolhead; the hotend is what docks. For each dock the plugin stores the **entry point**: the toolhead position where the tops of the hotend's bolt heads sit flush with the dock entry holes. Docking then pushes on by `dock_extra_y` (default 0) to seat the bolts.

**Docks are front-mounted.** The dock bar sits at the front of the printer (low Y), with the docks opening toward `+Y` (the print area). The toolhead enters a dock moving `-Y` and pulls out moving `+Y`. A dock beyond `front_dock_max_y` (default: the middle of the Y axis) is rejected ([details](documentation/README.md#front-dock-zone-front_dock_max_y)).

A change from `T0` to `T1` (every step finishes before the next starts):

1. **Prepare.** If the printer isn't homed: `G28`, then `Z_TILT_ADJUST` or `QUAD_GANTRY_LEVEL` if configured, and `G28 Z`. Then `SAVE_GCODE_STATE` and a Z hop of `z_hop` (default 5 mm). If the two hotends have different heaters, `T1` starts heating while still docked.
2. **Drop off T0.**
   1. Move in Y only to `safe_y` (behind the docks) and wait for it; X then moves only along `safe_y`. Travel to the dock there, then straight `-Y` to `(dock_x, dock_y + clear_y_dist)`; on a floating gantry also to `dock_z`.
   2. Move `-Y` to the entry point, then on by `dock_extra_y` if set.
   3. Slide X by `dock_x_travel` (default -5 mm) into the dock slot.
   4. Retract the shared extruder `lock_retract_dist` (default 3 mm) to unlock the hotend.
   5. Pull straight back `+clear_y_dist` (default 70 mm).
   6. Extrude `lock_engage_dist` (default 2 mm) to reset the lock.
3. **Pick up T1.**
   1. Y to `safe_y` again, X along it, then straight `-Y` to the staging point `(dock_x + dock_x_travel, dock_y + clear_y_dist)`.
   2. Move `-Y` to the entry point, then on by `dock_extra_y` if set.
   3. Retract `lock_retract_dist` so the hotend seats.
   4. Slide X back out of the slot (+5 mm).
   5. Extrude `lock_engage_dist` to lock the hotend on.
   6. Pull straight back `+clear_y_dist`.
4. **Finish.** Apply T1's offsets, pressure advance and retraction. Outside a print, park at the bed center; during a print, return to where the change started (both via `safe_y`). `RESTORE_GCODE_STATE`, then wait for T1's heater if it was heating.

With sensors, each drop-off and pick-up is checked. Offsets come from the calibration wizards or, with `probe_type: no_probe`, from values you enter. See the [tool change sequence](documentation/README.md#tool-change-sequence) for the details.

## Installation

On the printer (for example a Raspberry Pi running Klipper and Moonraker):

```bash
cd ~ && git clone https://github.com/ABG3D/dd-plugin.git
```

```bash
~/dd-plugin/install.sh
```

The installer:
- symlinks `dragons_den.py` and `dd_tool.py` into `~/klipper/klippy/extras/`, and the Moonraker component into `~/moonraker/moonraker/components/`
- creates `~/printer_data/config/dragons-den/` and copies `dragonsnest.cfg` into it. An existing file is never overwritten, and an older `config/dragonsnest.cfg` is moved there with the `printer.cfg` include updated.
- adds `[dragons_den]` and `[update_manager dragons_den]` (with `managed_services: klipper moonraker`) to `moonraker.conf` when they are missing
- adds the **Dragons Den** entry to Mainsail's sidebar (`.theme/navi.json`, merged with your own entries)
- copies the panel's background artwork to `.theme/dragons-den-bg.png`, where Moonraker serves it
- restarts Klipper and Moonraker, then checks the files it installed

Then:

1. Move your `[extruder]` and hotend `[heater_fan]` sections from `printer.cfg` into `~/printer_data/config/dragons-den/dragonsnest.cfg`, and fill in each further hotend's sections there.
2. Add the include to `printer.cfg`:

   ```ini
   [include dragons-den/dragonsnest.cfg]
   ```
3. Restart Klipper and reload Mainsail. **Dragons Den** appears in the left sidebar.
4. Calibrate the docks (`DD_CALIBRATE_DOCKS`), then the offsets (`DD_CALIBRATE_OFFSETS`).

Installer options: `-k <klipper dir>`, `-m <moonraker dir>`, `-c <config dir>`, `-n` (don't restart), `-s` (skip the sidebar entry), `-v` (only check the deployment, e.g. when the sidebar entry is missing).

**Updates** come through Mainsail's or Fluidd's Update Manager. Moonraker restarts Klipper and Moonraker, and the plugin then runs `FIRMWARE_RESTART` once so the MCUs resync ([details](documentation/README.md#updates-through-moonraker)).

### Uninstallation

```bash
~/dd-plugin/install.sh -u
```

This removes the Klipper and Moonraker symlinks and the sidebar entry, then restarts both services. Your `dragons-den/` folder is kept. Then:

1. Remove `[include dragons-den/dragonsnest.cfg]` from `printer.cfg`, and move your `[extruder]` / `[heater_fan]` sections back if you still need them.
2. Remove `[dragons_den]` and `[update_manager dragons_den]` from `moonraker.conf`.
3. Optionally delete `~/dd-plugin` and `~/printer_data/config/dragons-den/`.

## Configuration

Everything lives in **`~/printer_data/config/dragons-den/dragonsnest.cfg`**, one self-contained group of sections per hotend:

| Section | Holds |
|---|---|
| `[dragons_den]` | Global options: tool count, kinematics, probe type, dock motion, sensors |
| `[extruder]` | The shared extruder stepper + T0's heater, thermistor and PID |
| `[extruder1]`..`[extruderN]` | Heater-only sections: each further hotend's heater, thermistor and PID (no stepper pins) |
| `[heater_fan hotend_fan]`, `[heater_fan hotend_fan1]`.. | Each hotend's fan |
| `[dd_tool T0]`..`[dd_tool Tn]` | Each hotend's mapping, dock sensor pin, dock coordinates, XYZ offset and pressure advance |
| `#~#` block at the bottom | Runtime state written by the plugin (active tool, reference) |

The template in [`dragons-den/dragonsnest.cfg`](dragons-den/dragonsnest.cfg) documents every option. The values in it are examples to replace with your own. Calibration and PID results are written back into this file in place, keeping your comments.

See the [configuration reference](documentation/README.md#configuration-reference), the [G-code commands](documentation/README.md#g-code-commands) and [troubleshooting](documentation/README.md#troubleshooting-and-common-errors) in the full documentation.

## License

GPLv3, see [LICENSE](LICENSE).
