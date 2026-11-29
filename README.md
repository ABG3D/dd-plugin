# dd-plugin: Dragons Den for Klipper

Klipper plugin for the **Dragons Den** automated hotend changer (v0.0.1).

- Tool changes `T0`..`Tn` with dock/undock kinematics and per-tool G-code offsets
- `DD_CALIBRATE_DOCKS`: guided dock location calibration (fixed or floating gantry)
- `DD_CALIBRATE_OFFSETS`: guided tool offset calibration with an **eddy** probe, a **sexball** (calibration ball) or a **USB camera**
- Wizards run as native Klipper action prompts, so they work in **Mainsail and Fluidd** with no frontend changes
- A **Dragons Den** entry in Mainsail's left sidebar opens a control panel for settings, calibration, tool changes and the USB camera view
- Optional **toolhead and per-dock sensors**: the attached tool is detected automatically (also when you swap a hotend by hand), every dock and pickup is checked, and a hotend lost mid-print pauses the print
- Everything lives in **`dragons-den/dragonsnest.cfg`**, per hotend: heater, thermistor, PID, hotend fan, dock sensor, dock coordinates, XYZ offset and pressure advance. The plugin saves calibration and PID results there in place, keeping your comments
- All commands use the `DD_` prefix (`DD_CALIBRATE_DOCKS`, `DD_STATUS`, `DD_SET_CONFIG`, ...)

> **Status:** v0.0.1 has been tested against mocked Klipper objects only (`tests/`), not on a printer yet. Run the first tool changes slowly and keep a hand near the power switch.

## Repository layout

```
klippy/extras/dragons_den.py           Klipper module ([dragons_den])
klippy/extras/dd_tool.py               Loads the per-hotend [dd_tool T<n>] sections
dragons-den/dragonsnest.cfg            Config template: [dragons_den] + every hotend's sections
moonraker/dragons_den.py               Moonraker component (serves the pages below)
moonraker/dragons_den_panel.html       Dragons Den control panel (Mainsail sidebar)
moonraker/dragons_den_camera.html      Standalone camera page: live feed, crosshair, jog, Save
mainsail/navi.json, mainsail/custom.css  Mainsail sidebar entry and its styling
scripts/theme_install.py               Merges the sidebar entry into <config>/.theme/
scripts/check_deploy.py                Checks why the sidebar entry is missing (install.sh -v)
install.sh                             Symlink installer
tests/                                 pytest suite with Klipper mocks
```

## How a tool change works

The extruder stays on the shuttle; the hotend is what docks. For each dock the module stores the **entry point**: the toolhead position where the hotend's bolt heads sit in the dock entry holes.

**Docks are front-mounted.** The dock bar sits at the front of the printer (low Y) with the docks opening toward `+Y` (the print area). The toolhead enters a dock moving `-Y` and pulls out moving `+Y`. Dock positions in the rear are rejected: a dock's Y must be below the middle of the Y axis, or at most `front_dock_max_y` if you set it. A rejected dock is not saved, and a tool change to a stored rear dock fails with an error.

**Docking (put tool away):**
1. Z hop (`z_hop`), travel to the approach point `(dock_x, dock_y + clear_y_dist)`; on a floating gantry also move to `dock_z`
2. Move `-Y` to the entry point
3. Slide X by `dock_x_travel` (default -5 mm) into the dock
4. Retract the shared extruder `lock_retract_dist` (default 3 mm, `G1 E-3`) to unlock the hotend
5. Pull back `+Y` by `clear_y_dist` (default 70 mm)

**Pickup** is the reverse: approach at `(dock_x + dock_x_travel, dock_y + clear_y_dist)`, move `-Y` in, extrude `lock_retract_dist` to lock, slide X back (+5 mm), pull back `+Y`.

The toolhead then returns to where it started, shifted by the new tool's offset, and the G-code state is restored with `SET_GCODE_OFFSET X_ADJUST/Y_ADJUST/Z_ADJUST`, so any Z babystepping is kept.

If the extruder is below `min_extrude_temp`, the lock moves use `FORCE_MOVE` instead. That needs `enable_force_move: True` under `[force_move]`, or a hot hotend.

## Shared extruder, one heater per hotend

All hotends `T0`..`Tn` feed from **one extruder stepper that never leaves the toolhead**: `shared_extruder` (default `extruder`). Each hotend has its **own heater, thermistor and heater fan**. A tool change never switches motion queues: it keeps `ACTIVATE_EXTRUDER EXTRUDER=<shared_extruder>` (and switches back if something else changed it). Extrusion and the lock and unlock moves always run on that extruder.

### Hardware sections (`printer.cfg`)

`[extruder]` is the full extruder: the shared stepper pins plus T0's heater and thermistor. `[extruder1]`..`[extruderN]` are **heater-only** sections. Klipper accepts an `[extruderN]` without `step_pin` / `dir_pin` / `enable_pin`, so the stepper pins are defined once and there is no duplicate-pin error. Dragons Den refuses to start if a hotend's `[extruderN]` has its own stepper. Each heater gets its own `[heater_fan]`.

```ini
[extruder]                      # T0 heater + the shared stepper
step_pin: EBBCan:PD0
dir_pin: !EBBCan:PD1
enable_pin: !EBBCan:PD2
microsteps: 16
rotation_distance: 22.6789511
gear_ratio: 50:10
nozzle_diameter: 0.400
filament_diameter: 1.750
heater_pin: EBBCan:PB13
sensor_type: ATC Semitec 104NT-4-R025H42G
sensor_pin: EBBCan:PA3
control: pid
pid_Kp: 26.213
pid_Ki: 1.304
pid_Kd: 131.721
min_temp: 0
max_temp: 300
min_extrude_temp: 170

[heater_fan hotend_fan]
pin: EBBCan:PA0
heater: extruder

[extruder1]                     # T1: heater + thermistor only, no stepper pins
nozzle_diameter: 0.400
filament_diameter: 1.750
heater_pin: EBBCan:PB12
sensor_type: ATC Semitec 104NT-4-R025H42G
sensor_pin: EBBCan:PA4
control: pid
pid_Kp: 26.213
pid_Ki: 1.304
pid_Kd: 131.721
min_temp: 0
max_temp: 300
min_extrude_temp: 170

[heater_fan hotend_fan1]
pin: EBBCan:PA1
heater: extruder1
```

### Tool mapping (`[dd_tool T<n>]`)

```ini
[dragons_den]
shared_extruder: extruder

[dd_tool T0]
tool_number: 0
extruder: extruder              # shared motion
heater: extruder                # T0's heater
fan: hotend_fan

[dd_tool T1]
tool_number: 1
extruder: extruder              # shared motion
heater: extruder1               # T1's heater-only section
fan: hotend_fan1
pressure_advance: 0.055
standby_temp: 150
```

All of these sections live in `dragons-den/dragonsnest.cfg` (see [Persistence](#persistence-dragons-dendragonsnestcfg)). The `[dd_tool T<n>]` sections are optional; the older name `[dragons_den T<n>]` still works. Without one, T0 uses `extruder` and `hotend_fan`. Tn uses `extruder<n>` if it exists (else `[heater_generic hotend_t<n>]`, else the shared extruder's heater), and `hotend_fan<n>` if it exists. `extruder:` must name the shared extruder, `tool_number:` must match the section, and the fan must watch that hotend's heater. Otherwise Klipper stops with a config error that says what to fix.

### What changes with the hotend

- **Offsets.** Each tool's calibrated XYZ offset, stored in its `[dd_tool Tn]` section, is applied with `SET_GCODE_OFFSET` on every change.
- **Temperature commands.** `M104` / `M109` without `T` set the **active hotend's** heater (`extruder1` while T1 is on), even though `extruder` stays the active motion extruder. `M104 T<n>` sets `T<n>`'s heater (`redirect_temp_commands`).
- **`min_extrude_temp`.** Extrusion on the shared extruder is checked against the active hotend's heater, so T1 can print while T0's heater is off, and a cold T1 can't extrude. Lock and unlock moves are checked against the hotend being locked; if it is cold they use `FORCE_MOVE` (needs `enable_force_move: True` under `[force_move]`).
- **Heater handoff.** When the two hotends use different heaters, the incoming hotend is heated to the outgoing hotend's target while it is still docked. Once docked, the outgoing hotend drops to its `standby_temp` (default off). The change then waits until the new hotend is within `temp_tolerance` (`wait_for_temp`).
- **Pressure advance and retraction.** `SET_PRESSURE_ADVANCE EXTRUDER=<shared_extruder>` and `SET_RETRACTION` (with `[firmware_retraction]`) apply the hotend's own values on every change, a hand swap or `DD_SET_ACTIVE_TOOL`. A hotend without its own value gets the shared extruder's configured values.

`DD_SET_HOTEND TOOL=1 HEATER=extruder1 FAN=hotend_fan1 PRESSURE_ADVANCE=0.05` changes these and saves them to the `[dd_tool T1]` section of `dragons-den/dragonsnest.cfg`; pressure advance applies at once. The panel's **Hotends** card does the same.

## Toolhead and dock sensors

Both kinds of sensor are optional and independent. Each is a switch read like an endstop or button: **triggered means a hotend is seated**. Prefix the pin with `!` to invert it and `^` to enable the pull-up.

```ini
[dragons_den]
tool_count: 3
toolhead_sensor_pin: ^PG11      # hotend seated on the toolhead
dock_sensor_pin_t0: ^PG12       # T0 seated in its dock
dock_sensor_pin_t1: ^PG13
dock_sensor_pin_t2: ^toolboard:PB5
#dock_sensors_enabled: True     # False: build without dock sensors
#pause_on_detach: True          # PAUSE when a hotend is lost mid-print
#detach_gcode:                  # extra G-code run when that happens
#sensor_settle_time: 0.3        # seconds to let the pins report after a move
```

What the sensors do:

- **Automatic tool detection.** Whenever a pin changes, the plugin works out the attached tool. If the toolhead sensor is triggered and exactly one dock reports empty, that tool is the active one. This also works when you put a hotend on by hand without a tool-change command: its G-code offset is applied and it is saved as the active tool. Taking a hotend off by hand (not printing) sets the active tool to none.
- **Checked tool changes.** After docking, the toolhead must report empty and the tool's dock seated. After a pickup, the toolhead must report a hotend and the dock empty. Otherwise the command stops with an error, and the active tool keeps its last confirmed state. A tool change also refuses to start while the sensors contradict the active tool.
- **Detachment while printing.** If the toolhead sensor opens during a print without a tool change, the plugin marks the tool **Detached**, reports it with `!!` in the console, shows a prompt and runs `PAUSE` plus `detach_gcode`. With `pause_on_detach: False`, only `detach_gcode` runs. Push the hotend back on: it is detected and the error clears. Then check the print and `RESUME`. `DD_SET_ACTIVE_TOOL` clears the error too.
- **Builds without dock sensors** set `dock_sensors_enabled: False` (or switch off **Enable Dock Sensors** in the panel). Klipper then starts without registering any `dock_sensor_pin_t*` pins, even if they are still in the config. The toolhead sensor, if fitted, still confirms that a hotend is attached or removed, and still catches failed pickups and hotends lost mid-print. The active tool comes from tool changes, `DD_SET_ACTIVE_TOOL` and the state saved in `dragonsnest.cfg`. A hotend pushed on by hand can't be identified, so the indicator shows `Error` until you choose the tool with **Active Tool Override** in the panel (or `DD_SET_ACTIVE_TOOL TOOL=n`).
- During calibration wizards the plugin ignores sensor changes, because you swap tools by hand there. It re-checks the sensors when the wizard ends.

`printer.dragons_den` reports `tool_state` (`attached`, `none`, `detached`, or `unknown` when the sensors can't identify the hotend or contradict the active tool), `detected_tool`, and `sensors` (`toolhead` and `docks.T0`..`Tn` as `true`/`false`, or `null` when no pin is configured).

Without sensors, everything works as before: the active tool is whatever the last tool change or `DD_SET_ACTIVE_TOOL` set.

## Installation

### 1. Clone and install

On the printer (for example a Raspberry Pi running Klipper and Moonraker):

```bash
cd ~ && git clone https://github.com/ABG3D/dd-plugin.git
```

```bash
~/dd-plugin/install.sh
```

The installer:
- symlinks `klippy/extras/dragons_den.py` into `~/klipper/klippy/extras/`
- symlinks the Moonraker component into `~/moonraker/moonraker/components/`
- adds both symlinks to the Klipper and Moonraker `.git/info/exclude` files so `update_manager` doesn't report those repos as dirty
- symlinks `klippy/extras/dd_tool.py` too, which Klipper needs for the `[dd_tool T<n>]` sections
- creates `~/printer_data/config/dragons-den/` and copies `dragons-den/dragonsnest.cfg` into it, but only if that file doesn't exist yet. It is copied, not linked, because the plugin writes to it.
- moves an older `~/printer_data/config/dragonsnest.cfg` into `dragons-den/` (if `dragons-den/dragonsnest.cfg` already exists, the old file is renamed `dragonsnest.cfg.old` instead), and changes `[include dragonsnest.cfg]` in `printer.cfg` to `[include dragons-den/dragonsnest.cfg]`, keeping a backup as `printer.cfg.dd-backup`
- adds the **Dragons Den** sidebar entry to Mainsail by merging into `~/printer_data/config/.theme/navi.json` and `custom.css`. Your own entries and styles are kept: the Dragons Den link is matched by its URL, and its CSS sits between `dragons_den` marker comments, so re-running the installer replaces it instead of duplicating it. An invalid existing `navi.json` is left untouched and reported.
- restarts `klipper` and `moonraker`

Options: `-k <klipper dir>`, `-m <moonraker dir>`, `-c <config dir>`, `-n` (don't restart), `-s` (skip the Mainsail sidebar entry), `-u` (uninstall: removes the symlinks and the sidebar entry, keeps `dragons-den/`). `-v` only checks the deployment (see [Sidebar entry missing](#sidebar-entry-missing)). After installing, the installer runs the file part of that check.

### 2. printer.cfg

1. **Move** your `[extruder]` section and the hotend's `[heater_fan]` from `printer.cfg` into `dragons-den/dragonsnest.cfg`, replacing the examples there, and delete them from `printer.cfg`. Then fill in the `[extruder1]`.. and `[heater_fan hotend_fan1]`.. sections with each further hotend's heater, thermistor and fan pins. Options left in `printer.cfg`, or in its `SAVE_CONFIG` block, override this file; `DD_STATUS` and the panel list any that do.
2. Add the include:

```ini
[include dragons-den/dragonsnest.cfg]
```

Minimum settings:

```ini
[dragons_den]
tool_count: 3
kinematics_type: floating_gantry   # or fixed_gantry
probe_type: usb_camera             # or eddy / sexball
```

The plugin finds the file at `dragons-den/dragonsnest.cfg` next to `printer.cfg`; a file still at `~/printer_data/config/dragonsnest.cfg` is used if there is none there (with a warning in `klippy.log`). Keep it elsewhere only with `nest_file:`.

If you already have `T0`, `T1`, ... macros, remove them or set `register_t_commands: False` and call `DD_SELECT_TOOL TOOL=n` from your own macros.

### 3. moonraker.conf

```ini
# Serves the control panel (/server/dragons_den/panel) and the
# USB camera alignment page (/server/dragons_den/camera)
[dragons_den]

[update_manager dragons_den]
type: git_repo
path: ~/dd-plugin
origin: https://github.com/ABG3D/dd-plugin.git
primary_branch: main
managed_services: klipper moonraker
```

Restart Moonraker. Updates then appear in Mainsail/Fluidd under *Machine → Update Manager*.

The panel and camera pages talk to Klipper through Moonraker's API. If Moonraker requires authentication, your network must be listed under `trusted_clients` in `[authorization]`.

### 4. Open the Dragons Den panel

Reload Mainsail in the browser. A **Dragons Den** item with a nozzle icon appears in the left sidebar; it opens the control panel at `http://<printer>/server/dragons_den/panel` (the **← Mainsail** button returns to the dashboard). Mainsail loads `navi.json` and `custom.css` from `.theme`, but it does not run custom JavaScript (there is no `custom.js`), so the panel is its own page served by Moonraker rather than a view inside Mainsail.

The panel has no colour scheme of its own. It uses Vuetify's theme variables (`--v-theme-*`) and class names (`v-card`, `v-btn`, `v-chip`), and fills the variables from Mainsail's saved UI settings: light or dark mode and your primary colour. It also loads your `.theme/custom.css`, so your own theme overrides apply. The sidebar entry adds no colours either.

Fluidd has no sidebar extension mechanism. Open the panel URL directly, or use the same wizards there through Klipper's action prompts.

### Sidebar entry missing

Mainsail builds its sidebar from its own pages plus the links in `.theme/navi.json`. It finds that file through Moonraker's listing of `config/.theme` **when the page loads**, and each link can be switched off in Mainsail's **Settings → Navigation**. There is no `custom.js` hook: Mainsail never runs JavaScript from `.theme`, so a script can't add or mount the entry. If **Dragons Den** doesn't show up, run this on the printer:

```bash
~/dd-plugin/install.sh -v
```

It checks every link in the chain and prints a fix for each `FAIL`:

- **Files:** `.theme/navi.json` exists, is valid JSON (a broken file hides *all* custom links) and holds the Dragons Den entry with an SVG-path icon. Also checked: `.theme/custom.css`, `dragons-den/dragonsnest.cfg`, the `printer.cfg` include, `[dragons_den]` in `moonraker.conf` (without it the link opens a 404), and the Klipper and Moonraker symlinks.
- **What Mainsail sees through Moonraker** (`http://localhost:7125`, change with `-u` when running `scripts/check_deploy.py` directly): `navi.json` appears in the `config/.theme` listing and is served, the panel page answers, and the entry isn't switched off in the Navigation settings.

The usual causes are that `install.sh` was never run on the printer (or ran with `-s`), `.theme/` sits outside the folder Moonraker serves as `config`, or Mainsail wasn't reloaded. Reload with Ctrl+Shift+R.

## Dragons Den panel

The panel polls Klipper once a second and sends every action as a G-code command, so everything it does is also available from the console.

| Card | Controls |
|---|---|
| **Wizard** (while one runs) | Mirrors the open action prompt: instructions, jog buttons, Accept/OK/Save, Cancel |
| **Paper Z-Test (TESTZ)** (while Klipper's manual probe is active) | Current Z, `TESTZ` −1/−0.1/−0.05/−0.01 and +0.01/+0.05/+0.1/+1, Accept, Abort |
| **Attached Tool** | Large live indicator: `T0`..`Tn`, `None`, `Detached` or `Error` (sensors disagree), with badges for the toolhead sensor and every dock sensor (`seated`, `empty` or `n/a`), and the attached hotend's heater temperature / target and fan speed. With dock sensors off, the dock badges are hidden and an **Active Tool Override** selector (`None`, `T0`..`Tn`) appears |
| **Hotends** | One row per hotend: its heater, live temperature / target, heater fan and fan speed, with inputs to change the heater and `heater_fan`. **Hotend hardware** edits the selected hotend's heater pin, thermistor `sensor_type` / `sensor_pin`, max power, max temp, `min_extrude_temp`, PID `Kp` / `Ki` / `Kd` (or **PID Tune** at a target), fan pin, `heater_temp` and max power, pressure advance and smooth time, and dock sensor pin. **Save hotend to dragonsnest.cfg** sends only the changed fields (`DD_SET_HOTEND`). A red alert lists `dragonsnest.cfg` values that another file overrides |
| **Tool Control & Status** | `T0`..`Tn` quick select, Dock Active Tool, Home All, active tool, homed axes, position, dock sensor / dock / offset table, set the attached tool without motion |
| **Dock Calibration** | Calibrate All Docks, Calibrate T0..Tn (one tool each), Test Slow Dock; shows the front-dock limit and `+Y` clearance |
| **Offset Calibration** | Calibrate Offsets and Paper Z-Test for the selected tool, plus the controls of the running `probe_type` only: the USB camera live view (crosshair, Z-focus circle, 0.01 / 0.05 / 0.1 / 1.0 mm jog, Save), or the sexball or eddy instructions |
| **Settings & Persistence** | Common options (`tool_count`, `kinematics_type`, `dock_x_travel`, `lock_retract_dist`, `clear_y_dist`, `front_dock_max_y`, `probe_start_z`, `probe_type`), sensors (`toolhead_sensor_pin`, the **Enable Dock Sensors** switch, which saves at once, and the T0..Tn dock sensor pins, shown only while the switch is on and saved as `dock_sensor_pin` in each `[dd_tool Tn]`), then only the selected probe's options: sexball `ball_od`, `ball_center`, `ball_clearance`; eddy `eddy_xy_target`, `eddy_z_point`, `eddy_probe_method`; usb_camera `camera_position`, `camera_url`, `camera_circle_px`. **Save to dragonsnest.cfg** saves the visible fields only. Values saved but not yet applied (Klipper needs a restart) stay shown in the form |
| **Console** | Recent G-code responses |

**Saving settings** writes the values into the `[dragons_den]` section of `dragons-den/dragonsnest.cfg` (`DD_SET_CONFIG`); dock sensor pins go to each `[dd_tool Tn]`. Existing lines are replaced, commented-out options are uncommented in place, comments and the state block are kept. Klipper reads its config only at startup, so the panel then shows a **Restart Klipper** button. The settings must live in `dragonsnest.cfg`; if you moved `[dragons_den]` into `printer.cfg`, edit them there instead.

## Configuration reference

| Option | Default | Description |
|---|---|---|
| `tool_count` | `2` | Number of tools, `T0`..`T(n-1)`. T0 is the reference (offset 0,0,0) |
| `kinematics_type` | `fixed_gantry` | `fixed_gantry` (Trident: docks store X, Y) or `floating_gantry` (V2.4, SV08: docks store X, Y, Z) |
| `probe_type` | `usb_camera` | `eddy`, `sexball` or `usb_camera` |
| `dock_x_travel` | `-5.0` | X slide into the dock (undock uses the opposite sign) |
| `lock_retract_dist` | `3.0` | Extruder retract to unlock / extrude to lock |
| `clear_y_dist` | `70.0` | Pull-back clearance: the approach point is `dock_y + clear_y_dist` (`+Y`, toward the print area) |
| `front_dock_max_y` | middle of Y travel | Highest allowed dock Y (inclusive). Unset: dock Y must be below the middle of the Y axis |
| `travel_speed` / `dock_speed` / `verify_speed` | `150` / `50` / `10` | mm/s |
| `z_speed` / `jog_speed` / `lock_speed` | `15` / `50` / `20` | mm/s |
| `z_hop` | `5` | Z lift before a tool change and before calibration homing |
| `shared_extruder` | `extruder` | The one toolhead extruder all hotends share: lock / unlock moves, pressure advance, `ACTIVATE_EXTRUDER`. `extruder:` is the old name and still accepted |
| `wait_for_temp` | `True` | After changing between hotends with different heaters, wait for the new hotend's heater |
| `temp_tolerance` | `2` | °C below target that counts as reached |
| `redirect_temp_commands` | `True` | Send `M104` / `M109` to the active hotend's heater (only when a hotend has its own heater) |
| `register_t_commands` | `True` | Register `T0`..`Tn` |
| `ball_od` | (none) | sexball: ball diameter from calipers (required for sexball) |
| `ball_center` | (none) | sexball: estimated center `x, y` (ball on the bed) or `x, y, z` |
| `ball_clearance` | `5` | sexball: height above the ball top for approach |
| `eddy_xy_target` | (none) | eddy: fixed XY target used to align each nozzle |
| `eddy_z_point` | (none) | eddy: bed spot each nozzle probes for Z |
| `eddy_probe_method` | `tap` | eddy: sent as `PROBE METHOD=<value>`; empty for plain `PROBE` |
| `probe_start_z` | `5` | eddy: Z height to start probing from |
| `camera_position` | (none) | usb_camera: estimated `x, y, z` with T0 over the lens |
| `camera_url` | `/webcam/?action=stream` | usb_camera: MJPEG stream shown on the alignment page |
| `camera_circle_px` | `60` | usb_camera: default focus circle radius (stream pixels) |
| `paper_test_point` | bed center | Bed spot `x, y` for `DD_PAPER_TEST` |
| `toolhead_sensor_pin` | (none) | Switch that is triggered while a hotend is seated on the toolhead |
| `dock_sensor_pin_t0` .. `dock_sensor_pin_t<n-1>` | (none) | Older place for the dock sensor pins; `dock_sensor_pin` in `[dd_tool Tn]` wins. `DD_SET_CONFIG` moves them there |
| `dock_sensors_enabled` | `True` | `False` ignores all dock sensor pins (not registered, not required). The active tool is then tracked by tool changes, `DD_SET_ACTIVE_TOOL` and `dragonsnest.cfg` |
| `pause_on_detach` | `True` | `PAUSE` when the toolhead loses its hotend during a print |
| `detach_gcode` | (none) | Extra G-code run when a hotend is lost during a print |
| `sensor_settle_time` | `0.3` | Seconds to wait for the sensor pins after a dock or pickup before checking them |
| `nest_file` | `dragons-den/dragonsnest.cfg` next to `printer.cfg` | Path of `dragonsnest.cfg` |

Per-hotend options go in a `[dd_tool T<n>]` section (older name: `[dragons_den T<n>]`):

| Option | Default | Description |
|---|---|---|
| `tool_number` | from the section name | Optional; must match `T<n>` |
| `extruder` | `shared_extruder` | Motion extruder; must be the shared extruder |
| `heater` | T0: `extruder`; Tn: `extruder<n>`, else `hotend_t<n>`, else the shared extruder's heater | Heater of this hotend (a heater-only `[extruderN]` or a `heater_generic`) |
| `fan` | `hotend_fan` (T0) / `hotend_fan<n>` when defined | `[heater_fan <name>]` of this hotend; must watch its heater |
| `dock_sensor_pin` | (none) | Switch triggered while this hotend sits in its dock |
| `dock_x` / `dock_y` / `dock_z` | (written) | Dock entry point, written by `DD_CALIBRATE_DOCKS` (`dock_z` on a floating gantry only) |
| `offset_x` / `offset_y` / `offset_z` | (written) | XYZ offset from T0, written by `DD_CALIBRATE_OFFSETS`, `DD_PAPER_TEST` and `DD_SET_OFFSET` (0 for T0) |
| `pressure_advance` / `pressure_advance_smooth_time` | shared extruder's values | Applied with `SET_PRESSURE_ADVANCE` on pickup (`smooth_time` is the older name) |
| `retract_length` / `retract_speed` / `unretract_extra_length` / `unretract_speed` | `[firmware_retraction]` values | Applied with `SET_RETRACTION` on pickup |
| `standby_temp` | `0` | Target of this hotend's heater once docked (only when the next hotend uses a different heater) |

## Persistence (`dragons-den/dragonsnest.cfg`)

`~/printer_data/config/dragons-den/dragonsnest.cfg` holds **every setting of every hotend**, each one self-contained:

```ini
[dragons_den]                   # global options
tool_count: 2
...

[extruder]                      # T0: shared stepper pins + T0 heater
step_pin: EBBCan:PD0            #   (dir_pin, enable_pin, rotation_distance, ...)
heater_pin: EBBCan:PB13
sensor_type: ATC Semitec 104NT-4-R025H42G
sensor_pin: EBBCan:PA3
min_temp: 0
max_temp: 300
max_power: 1.0
min_extrude_temp: 170
control: pid
pid_Kp: 22.2
pid_Ki: 1.08
pid_Kd: 114

[heater_fan hotend_fan]         # T0 hotend fan
pin: EBBCan:PA0
max_power: 1.0
heater: extruder
heater_temp: 50.0

[dd_tool T0]                    # T0 mapping, dock, offset, tuning
tool_number: 0
extruder: extruder
heater: extruder
fan: hotend_fan
dock_sensor_pin: ^PG12
dock_x: 50
dock_y: 10
offset_x: 0
offset_y: 0
offset_z: 0
pressure_advance: 0.04
pressure_advance_smooth_time: 0.04

[extruder1]                     # T1: heater only, no stepper pins
nozzle_diameter: 0.400
filament_diameter: 1.750
heater_pin: EBBCan:PB12
sensor_type: ATC Semitec 104NT-4-R025H42G
sensor_pin: EBBCan:PA4
min_temp: 0
max_temp: 300
max_power: 1.0
min_extrude_temp: 170
control: pid
pid_Kp: 22.2
pid_Ki: 1.08
pid_Kd: 114

[heater_fan hotend_fan1]        # T1 hotend fan
pin: EBBCan:PA1
max_power: 1.0
heater: extruder1
heater_temp: 50.0

[dd_tool T1]
tool_number: 1
extruder: extruder
heater: extruder1
fan: hotend_fan1
dock_sensor_pin: ^PG13
dock_x: 120.25
dock_y: 10.5
offset_x: 0.125
offset_y: -0.25
offset_z: 0.05
pressure_advance: 0.045
pressure_advance_smooth_time: 0.04

#~# ---- Dragons Nest state (written by dragons_den; do not edit below) ----
#~# [state]
#~# active_tool = 1
```

What writes where:

| Saved by | Written to |
|---|---|
| `DD_CALIBRATE_DOCKS` | `dock_x`, `dock_y` (and `dock_z`) in `[dd_tool Tn]` |
| `DD_CALIBRATE_OFFSETS`, `DD_PAPER_TEST`, `DD_SET_OFFSET` | `offset_x`, `offset_y`, `offset_z` in `[dd_tool Tn]` |
| `DD_PID_CALIBRATE TOOL=n TARGET=t` | `control`, `pid_Kp`, `pid_Ki`, `pid_Kd` in the hotend's heater section (`[extruder]` / `[extruderN]`). The result is taken out of `SAVE_CONFIG`, so it can't be overridden by `printer.cfg` (Mainsail may still show a pending `SAVE_CONFIG`, which only clears an old autosaved PID) |
| `DD_SET_HOTEND` / the panel's Hotends card | heater section: `heater_pin`, `sensor_type`, `sensor_pin`, `min_temp`, `max_temp`, `max_power`, `min_extrude_temp`, `control`, `pid_Kp/Ki/Kd`, `nozzle_diameter`, `filament_diameter`; `[heater_fan <fan>]`: `pin`, `max_power`, `heater_temp`; `[dd_tool Tn]`: `heater`, `fan`, `dock_sensor_pin`, pressure advance, retraction, `standby_temp` |
| `DD_SET_CONFIG` / the panel's Settings card | `[dragons_den]` (dock sensor pins: `[dd_tool Tn]`) |
| any change of the active tool, the T0 reference | the `#~#` block |

Values are rewritten in place: an existing line is replaced, a commented-out one is uncommented, a missing one is added at the end of its section, and a missing section is appended. Comments, blank lines and every other section stay as they are, and each write is atomic. Docks and offsets need no restart. Hardware values (pins, thermistor, PID, fan) apply after a Klipper restart; the panel then shows **Restart Klipper**. `DD_SET_HOTEND` can also create a new hotend (`HEATER=extruder2` with `HEATER_PIN`, `SENSOR_TYPE`, `SENSOR_PIN`, plus `FAN_PIN`), filling in Klipper's other required options with defaults; tune its PID afterwards.

At startup the plugin compares the file with the config Klipper actually runs. Values that `printer.cfg` (read after the include) or its `SAVE_CONFIG` block override are listed by `DD_STATUS`, `printer.dragons_den.config_conflicts` and the panel.

Older files: docks and offsets in the old `#~# [tool Tn]` state block are read and moved into `[dd_tool Tn]` on the next save.

## First-run calibration

Home and test basic motion before you start. Calibrate docks first, then offsets.

### 1. Dock locations: `DD_CALIBRATE_DOCKS`

A prompt opens for each tool, starting at T0 (`TOOL=n` starts at another tool):

1. Attach `Ti` to the toolhead by hand.
2. Jog with the prompt buttons, or press **Motors off** and push the toolhead by hand, until the bolt heads sit centered in the dock entry hole. Align X and Y on a fixed gantry; X, Y and Z on a floating gantry. Jogging works before homing: the plugin assumes mid-travel and measures the real position afterwards.
3. Press **Accept**. The toolhead pulls back `clear_y_dist` in `+Y` (out of the front dock), then homes `Y`, `X` (and `Z` on a floating gantry). The plugin counts the motor steps of that whole trip, works out the absolute dock position and saves it. A position in the rear half of the bed (or above `front_dock_max_y`) is rejected and not saved; re-position and press Accept again.
   **Motor skips corrupt the step count. If anything skips or crashes, restart the sequence.**
4. **Run slow verification dock?**
   - **Yes:** at `verify_speed` it moves to the approach point `dock_y + 70`, enters the dock moving `-Y`, slides X `-5`, retracts 3 mm to unlock and pulls back `+Y` 70 mm, leaving the tool in its dock.
   - **No:** dock the tool by hand.
5. Attach the next tool and press **Continue**.

### 2. Tool offsets: `DD_CALIBRATE_OFFSETS`

Run without arguments to pick a tool, or use `DD_CALIBRATE_OFFSETS TOOL=n`. T0 is measured first as the reference. Later single-tool runs reuse the stored T0 reference until you change `probe_type`. If docks are calibrated and the printer is homed, tools are swapped automatically. Otherwise the wizard asks you to swap by hand.

**sexball**
1. Set `ball_od` (calipers) and `ball_center` in `[dragons_den]`.
2. The nozzle moves above the estimated ball center. Jog (or turn motors off and move by hand) until the nozzle is centered over the ball, then press **OK**. Z lifts `z_hop`, the printer homes Y, X, Z, and the XY position is recorded.
3. Klipper's native manual probe opens (the Mainsail/Fluidd "TESTZ" dialog). Lower the nozzle onto the top of the ball with a paper test and **ACCEPT**. The Z result is saved.

**eddy**
1. Requires `[probe_eddy_current]`. For Z, `eddy_probe_method: tap` (default) needs a Klipper version with eddy tap support. A shuttle-mounted eddy coil can't see the nozzle without touching.
2. XY: jog the nozzle onto `eddy_xy_target` (a fixed pin or mark) and press **OK**. The printer homes to measure, as with the sexball. An eddy sensor can't locate the nozzle in XY, so this step is manual.
3. Z: every nozzle probes the same bed spot (`eddy_z_point`, adjusted for the tool's XY offset) with `PROBE METHOD=tap`.

**usb_camera**
1. Mount an upward-facing USB camera (crowsnest) and set `camera_position` and `camera_url`.
2. Open the **Dragons Den** panel from Mainsail's sidebar (the live view is in its Offset Calibration card), or the standalone page `http://<printer>/server/dragons_den/camera`. The standalone page can also be added in Mainsail as a webcam with service **HTML/iframe** so it shows on the dashboard.
3. Pick the tool and press **Start calibration**. The nozzle moves over the camera.
4. Use the 0.01 / 0.05 / 0.1 / 1.0 mm jog buttons under the feed to center the nozzle on the crosshair, and use Z to focus it to the reference circle (the slider adjusts the circle size).
5. Press **Save**. The plugin computes the offset from T0 and writes it to `offset_x`/`offset_y`/`offset_z` in that hotend's `[dd_tool Tn]` section.

The printer prompt shows the same jog and Save controls if you'd rather stay in Mainsail/Fluidd.

**Paper Z-Test (`DD_PAPER_TEST`)** measures only a tool's Z offset, with Klipper's manual probe at `paper_test_point`. Run it for T0 first; that result is the Z reference. Each later tool then gets `offset_z = z(Ti) - z(T0)`, while its X/Y offsets stay as they were. Every nozzle tests the same bed spot, because the tool's XY offset is applied when moving there.

## G-code commands

| Command | Description |
|---|---|
| `T0`..`Tn` | Change tool |
| `DD_SELECT_TOOL TOOL=n` | Change tool; `TOOL=-1` parks the active tool |
| `DD_SET_ACTIVE_TOOL TOOL=n` | Tell the plugin which tool is attached (no motion; `-1` = none); also clears a detached-tool error |
| `DD_SET_OFFSET TOOL=n [X=] [Y=] [Z=]` | Set an offset by hand |
| `DD_CALIBRATE_DOCKS [TOOL=n] [SINGLE=1]` | Dock calibration wizard; `SINGLE=1` calibrates only `TOOL` |
| `DD_TEST_DOCK` | Slowly dock the active tool (`verify_speed`, front dock, `+Y` clearance) |
| `DD_CALIBRATE_OFFSETS [TOOL=n]` | Offset calibration wizard |
| `DD_PAPER_TEST [TOOL=n]` | Z-only offset by manual paper test (T0 first) |
| `DD_CAMERA_SAVE` | Save during usb_camera calibration |
| `DD_SET_CONFIG [OPTION=value ...]` | Write `[dragons_den]` options to `dragonsnest.cfg` (restart to apply). Accepts every option in the Settings card, e.g. `DD_SET_CONFIG PROBE_TYPE=eddy EDDY_XY_TARGET=120,130 CAMERA_URL="/webcam/?action=stream"` or `DD_SET_CONFIG DOCK_SENSORS_ENABLED=False TOOLHEAD_SENSOR_PIN=^PG11 DOCK_SENSOR_PIN_T0=none`. `=none` unsets an optional value |
| `DD_SET_HOTEND TOOL=n [HEATER=] [FAN=] [DOCK_SENSOR_PIN=] [PRESSURE_ADVANCE=] [PRESSURE_ADVANCE_SMOOTH_TIME=] [RETRACT_LENGTH=] [RETRACT_SPEED=] [UNRETRACT_EXTRA_LENGTH=] [UNRETRACT_SPEED=] [STANDBY_TEMP=] [HEATER_PIN=] [SENSOR_TYPE=] [SENSOR_PIN=] [MIN_TEMP=] [MAX_TEMP=] [MAX_POWER=] [MIN_EXTRUDE_TEMP=] [CONTROL=] [PID_KP=] [PID_KI=] [PID_KD=] [NOZZLE_DIAMETER=] [FILAMENT_DIAMETER=] [FAN_PIN=] [FAN_MAX_POWER=] [FAN_HEATER_TEMP=]` | Change a hotend and save it to its sections in `dragons-den/dragonsnest.cfg`. Quote values with spaces: `SENSOR_TYPE="Generic 3950"`. Tuning applies at once; hardware after a restart; `=none` unsets an optional value. `DD_SET_TOOL_PARAMS` is the older name |
| `DD_PID_CALIBRATE TOOL=n TARGET=t` | `PID_CALIBRATE` the hotend's heater and save the result to its heater section in `dragonsnest.cfg` |
| `DD_JOG [X=] [Y=] [Z=]` / `DD_JOG_STEP STEP=` | Wizard jogging |
| `DD_STATUS` | Print docks, offsets, active tool and sensor states |
| `DD_ABORT` | Close the running wizard |

The plugin's state is also available to macros and the UI as `printer.dragons_den` (`active_tool`, `tool_state`, `sensors`, `docks`, `offsets`, `shared_extruder`, `tools.Tn` with each hotend's heater and tuning, `wizard`, ...).

**Renamed in this version:** all commands used to start with `DRAGONS_`. Replace `DRAGONS_` with `DD_` in your macros; `DRAGONS_SAVE_SETTINGS` is now `DD_SET_CONFIG`.

## Development

```bash
python3 -m pip install pytest
```

```bash
python3 -m pytest
```

The tests mock Klipper's `printer`, `gcode`, `toolhead` (with step-counting steppers) and `reactor`. They cover:
- fixed and floating gantry dock calibration, the front-dock limit and `+Y` clearance
- all three offset modes and the paper Z-test
- tool change kinematics and test docking
- the shared extruder: every tool's lock moves and pressure advance on the one extruder, no extruder switching, per-hotend offsets, heater mapping and handoff, retraction, `M104`/`M109` redirection, `DD_SET_TOOL_PARAMS`
- `dragons-den/dragonsnest.cfg`: the template's complete per-hotend sections, docks and offsets written to and read back from `[dd_tool Tn]`, comments kept, migration of the old state block and `[dragons_den Tn]`, `DD_SET_HOTEND` hardware writes and new hotends, `DD_PID_CALIBRATE`, override detection, `install.sh` migration
- multi-hotend setups: `[extruder]` with the stepper plus heater-only `[extruder1]`/`[extruder2]`, per-hotend `[heater_fan]`, `min_extrude_temp` checked on the active hotend, rejected `[extruderN]` with a stepper, mismatched fans and non-shared `extruder:`
- toolhead and dock sensors: hand-attachment detection, ambiguous states, checked docks and pickups, detachment mid-print
- `dock_sensors_enabled` on and off: dock pins skipped, toolhead-only tracking, manual override, saving to `dragonsnest.cfg`
- `dragonsnest.cfg` persistence and settings saving
- the panel's prompt mirroring
- the Mainsail sidebar merge and `install.sh`
- the deployment check (`install.sh -v`): every file and Moonraker step Mainsail needs for the sidebar entry, and the pages' JavaScript syntax (`node --check`, skipped without Node.js)
- the Moonraker component

## License

GPLv3, see [LICENSE](LICENSE).
