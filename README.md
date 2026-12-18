# dd-plugin: Dragons Den for Klipper

Klipper plugin for the **Dragons Den** automated hotend changer (v0.0.1).

Dragons Den swaps **hotends**, not whole toolheads. One extruder stepper stays on the toolhead and feeds every hotend `T0`..`Tn`. Each hotend has its own nozzle, heater, thermistor and hotend fan, and parks in a dock on a front-mounted dock bar.

- **Tool changes** `T0`..`Tn` with dock/undock kinematics, per-hotend XYZ offsets, heater handoff, pressure advance and retraction
- **Guided calibration** of dock positions and tool offsets: eddy probe, calibration ball (sexball), USB camera or paper test
- **Native wizards:** they run as Klipper action prompts, so they work in Mainsail and Fluidd
- **Optional sensors:** toolhead and per-dock sensors detect the attached hotend (also when swapped by hand), check every dock and pickup, and pause a print when a hotend is lost
- **Control panel** in Mainsail's sidebar: a dashboard of movable, resizable cards for tool control, sensors, calibration and the camera view, plus a Settings drawer with per-hotend tabs (heater, fan, PID, dock, offset, color)
- **Per-hotend temperatures and PID tuning:** set each hotend's heater on its own (`DD_SET_TEMP`, `M104 T<n>`), and PID-tune it with the result saved to its own heater section (`DD_PID_TUNE`)
- **Slicer setup:** OrcaSlicer and PrusaSlicer settings, with `PRINT_START` / `PRINT_END` macros, in the [slicer guide](documentation/README.md#slicer-configuration-orcaslicer-and-prusaslicer); `DD_STOW_HOTEND` docks the hotend at the end of a print
- **One config file**, `dragons-den/dragonsnest.cfg`, holds every hotend's hardware and calibration; the plugin writes results there in place

> **Status:** v0.0.1 has been tested against mocked Klipper objects only, not on a printer yet. Run the first tool changes slowly and keep a hand near the power switch.

**Full documentation:** [documentation/README.md](documentation/README.md). It covers configuration examples, sensors, the panel guide with screenshots, calibration, every option and command, and troubleshooting.

![Dragons Den panel](documentation/images/card-attached-tool.png)

## How a tool change works

The extruder stays on the toolhead; the hotend is what docks. For each dock the plugin stores the **entry point**: the toolhead position where the tops of the hotend's bolt heads sit flush with the dock entry holes. Docking then pushes on by `dock_extra_y` (default 0) to seat the bolts.

**Docks are front-mounted.** The dock bar sits at the front of the printer (low Y), with the docks opening toward `+Y` (the print area). The toolhead enters a dock moving `-Y` and pulls out moving `+Y`. A dock beyond `front_dock_max_y` (default: the middle of the Y axis) is rejected ([details](documentation/README.md#front-dock-zone-front_dock_max_y)).

A change from `T0` to `T1` (every step finishes, `wait_moves()`, before the next starts):

1. **Prepare.** If the printer isn't homed: `G28`, then `Z_TILT_ADJUST` or `QUAD_GANTRY_LEVEL` if configured, and `G28 Z`. Then `SAVE_GCODE_STATE`, the G-code offset to `0, 0, 0` (it stays there for the whole dock and undock), and a Z hop of `z_hop` (default 5 mm). If the two hotends have different heaters, `T1` starts heating while still docked.
2. **Dock T0** (drop-off):
   1. Move Y to `safe_y` (behind the docks).
   2. Align X to `dock_x` (and Z to `dock_z` on a floating gantry) at `safe_y`, then move `-Y` to the dock entry `dock_y`.
   3. If `dock_extra_y` > 0, push on `-Y` to `dock_y - dock_extra_y`.
   4. Slide X by `dock_x_travel` (default -5 mm) into the dock lock.
   5. Retract `lock_retract_dist` (default 3 mm) on the shared extruder: unlock.
   6. Pull straight back `+Y` to `safe_y`.
   7. Extrude `lock_engage_dist` (default 0.5 mm): lock.
3. **Undock T1** (pick-up), with no Z move after the drop-off:
   1. Move Y to `safe_y`.
   2. Align X to the locked slot `dock_x + dock_x_travel` (and Z) at `safe_y`, then move `-Y` into the dock, stopping 5 mm short (`dock_y + undock_pre_entry_offset`).
   3. Retract `lock_retract_dist` (3 mm): unlock while short.
   4. Move `-Y` fully in to `dock_y - dock_extra_y`, so the hotend seats on the toolhead.
   5. Slide X back +5 mm to `dock_x`.
   6. Pull straight back `+Y` to `safe_y`.
   7. Extrude `lock_engage_dist` (0.5 mm): lock the hotend onto the toolhead.
4. **Finish.** Only now, with T1 undocked and locked at `safe_y`, set T1's offsets (`SET_GCODE_OFFSET X= Y= Z=`, absolute), pressure advance and retraction, then return to the position saved at the start of the swap (X/Y via `safe_y`, then Z), so T1's nozzle is where T0's was. A stow (`DD_STOW_HOTEND`), a park-only change (`TOOL=-1`) or a swap that had to home first parks at the bed center, with the offset left at `0, 0, 0`. Then wait for T1's heater if it was heating.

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
