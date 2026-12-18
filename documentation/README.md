# Dragons Den: full documentation

This is the complete guide to the Dragons Den Klipper plugin. The [project README](../README.md) covers the overview, how a tool change works, and installation.

> **All configuration snippets on this page are examples.** Pin names (`EBBCan:PD0`, `^PG12`, ...), PID values, coordinates and paths are placeholders. Replace them with the values for your own printer, board and wiring.

**Contents**

- [Shared extruder configuration](#shared-extruder-configuration)
- [What changes with a hotend](#what-changes-with-a-hotend)
- [Toolhead and dock sensors](#toolhead-and-dock-sensors)
- [Tool change sequence](#tool-change-sequence)
- [Safe Y (collision avoidance): `safe_y`](#safe-y-collision-avoidance-safe_y)
- [Automatic homing and leveling](#automatic-homing-and-leveling)
- [Manual offsets: `probe_type: no_probe`](#manual-offsets-probe_type-no_probe)
- [Front dock zone: `front_dock_max_y`](#front-dock-zone-front_dock_max_y)
- [Dock depth: `dock_extra_y`](#dock-depth-dock_extra_y)
- [`printer.cfg` and `moonraker.conf` setup](#printercfg-and-moonrakerconf-setup)
- [Updates through Moonraker](#updates-through-moonraker)
- [Persistence: `dragons-den/dragonsnest.cfg`](#persistence-dragons-dendragonsnestcfg)
- [Mainsail panel guide](#mainsail-panel-guide)
- [Hotend colors](#hotend-colors)
- [Hotend temperatures and PID tuning](#hotend-temperatures-and-pid-tuning)
- [Slicer configuration (OrcaSlicer and PrusaSlicer)](#slicer-configuration-orcaslicer-and-prusaslicer)
- [First-run calibration](#first-run-calibration)
- [Configuration reference](#configuration-reference)
- [G-code commands](#g-code-commands)
- [Troubleshooting and common errors](#troubleshooting-and-common-errors)
- [Development](#development)

---

## Shared extruder configuration

All hotends `T0`..`Tn` feed from **one extruder stepper that never leaves the toolhead**: `shared_extruder` (default `extruder`). Each hotend has its **own heater, thermistor and heater fan**. A tool change never switches motion queues. It keeps `ACTIVATE_EXTRUDER EXTRUDER=<shared_extruder>`, and switches back if something else changed it. Extrusion and the lock and unlock moves always run on that extruder.

### Hardware sections (example)

`[extruder]` is the full extruder: the shared stepper pins plus T0's heater and thermistor. `[extruder1]`..`[extruderN]` are **heater-only** sections. Klipper accepts an `[extruderN]` without `step_pin`, `dir_pin` or `enable_pin`, so the stepper pins are defined once and there is no duplicate-pin error. Dragons Den refuses to start if a hotend's `[extruderN]` has its own stepper. Each heater gets its own `[heater_fan]`.

These sections belong in `dragons-den/dragonsnest.cfg` (see [Persistence](#persistence-dragons-dendragonsnestcfg)).

```ini
# EXAMPLE - replace every pin and value with your own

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

### Tool mapping: `[dd_tool T<n>]` (example)

```ini
# EXAMPLE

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

The `[dd_tool T<n>]` sections are optional, and the older name `[dragons_den T<n>]` still works. Without a section:
- T0 uses `extruder` and `hotend_fan`.
- Tn uses `extruder<n>` if it exists, otherwise `[heater_generic hotend_t<n>]`, otherwise the shared extruder's heater. Its fan is `hotend_fan<n>` if that exists.

Klipper stops with a config error that says what to fix in any of these cases:
- `extruder:` doesn't name the shared extruder.
- `tool_number:` doesn't match the section name.
- The fan doesn't watch that hotend's heater.

## What changes with a hotend

| Stays on the toolhead (shared) | Swaps with each hotend |
|---|---|
| Extruder stepper, gears and its motion queue (`[extruder]` stepper pins, `rotation_distance`, ...) | Nozzle (`nozzle_diameter`) |
| Toolhead sensor (`toolhead_sensor_pin`) | Heater (`heater_pin`, `max_power`, `max_temp`, ...) in `[extruder]` (T0) or `[extruderN]` |
| The lock / unlock mechanism driven by the extruder (`lock_retract_dist`) | Thermistor (`sensor_type`, `sensor_pin`) |
| Part cooling fan, probe, toolboard wiring | Hotend fan (`[heater_fan hotend_fanN]`) |
| | PID tuning (`pid_Kp`, `pid_Ki`, `pid_Kd`) |
| | XYZ offset from T0 (`offset_x/y/z`) |
| | Pressure advance and smooth time, retraction, `standby_temp` |
| | Dock position (`dock_x/y/z`) and dock sensor (`dock_sensor_pin`) |

What the plugin does on every change:

- **Offsets.** Each tool's XYZ offset, stored in its `[dd_tool Tn]` section, is set as the G-code offset (`SET_GCODE_OFFSET X= Y= Z=`, absolute) once that hotend is attached, and is reset to `0, 0, 0` for every dock and undock ([offset isolation](#offsets-during-docking-always-0-0-0)). A Z babystep made during a print isn't carried to the next hotend: each hotend starts from its own `offset_z`.
- **Temperature commands.** `M104` / `M109` without `T` set the **active hotend's** heater (`extruder1` while T1 is on), even though `extruder` stays the active motion extruder. `M104 T<n>` sets `T<n>`'s heater (`redirect_temp_commands`).
- **`min_extrude_temp`.** Extrusion on the shared extruder is checked against the active hotend's heater. T1 can print while T0's heater is off, and a cold T1 can't extrude. Lock and unlock moves are checked against the hotend being locked. If it is cold, they use `FORCE_MOVE`, which needs `enable_force_move: True` under `[force_move]`.
- **Heater handoff.** This applies when the two hotends use different heaters:
  1. The incoming hotend is heated to the outgoing hotend's target while it is still docked.
  2. Once docked, the outgoing hotend drops to its `standby_temp` (default: off).
  3. The change waits until the new hotend is within `temp_tolerance` (`wait_for_temp`).
- **Pressure advance and retraction.** `SET_PRESSURE_ADVANCE EXTRUDER=<shared_extruder>` and `SET_RETRACTION` (with `[firmware_retraction]`) apply the hotend's own values. This happens on every change, on a hand swap, and on `DD_SET_ACTIVE_TOOL`. A hotend without its own value gets the shared extruder's configured values.

`DD_SET_HOTEND TOOL=1 HEATER=extruder1 FAN=hotend_fan1 PRESSURE_ADVANCE=0.05` changes these and saves them to `[dd_tool T1]`. Pressure advance applies at once. The panel's **Hotends** card does the same.

## Toolhead and dock sensors

Both kinds of sensor are optional and independent. Each is a switch read like an endstop or button: **triggered means a hotend is seated**.

Pin syntax is the same as for Klipper endstops:

| Prefix | Meaning | Example |
|---|---|---|
| (none) | Pin as is | `PG11` |
| `^` | Enable the MCU's pull-up resistor | `^PG11` |
| `~` | Enable the pull-down resistor (MCUs that have one) | `~PG11` |
| `!` | Invert: use when the switch reads open while a hotend is seated | `!PG11`, `^!PG11` |
| `<mcu>:` | Pin on another MCU (toolboard) | `^toolboard:PB5` |

```ini
# EXAMPLE - [dragons_den] in dragons-den/dragonsnest.cfg

[dragons_den]
tool_count: 3
toolhead_sensor_pin: ^PG11      # hotend seated on the toolhead
#toolhead_sensor_enabled: True  # False: switch it off, keep the pin
#dock_sensors_enabled: True     # False: build without dock sensors
#pause_on_detach: True          # PAUSE when a hotend is lost mid-print
#detach_gcode:                  # extra G-code run when that happens
#sensor_settle_time: 0.3        # seconds to let the pins report after a move

# EXAMPLE - each dock's sensor lives in its hotend's section
[dd_tool T0]
dock_sensor_pin: ^PG12          # T0 seated in its dock

[dd_tool T1]
dock_sensor_pin: ^PG13
#dock_sensor_enabled: True      # False: switch this dock's sensor off

[dd_tool T2]
dock_sensor_pin: ^toolboard:PB5
```

**Switching single sensors off.** `toolhead_sensor_enabled: False` (in `[dragons_den]`) or `dock_sensor_enabled: False` (in a `[dd_tool Tn]`) keeps the pin in the file but stops Klipper from reading it, as if it weren't wired. Use it for a broken or unreliable switch. The panel's **Sensors** card does this with one switch per sensor (`DD_SET_CONFIG TOOLHEAD_SENSOR_ENABLED=False`, `DD_SET_CONFIG DOCK_SENSOR_T1_ENABLED=False`); like every pin change, it applies after a Klipper restart. `dock_sensor_t<n>_enabled` in `[dragons_den]` is read too; `DD_SET_CONFIG` writes it into the tool's section.

**Querying.** `DD_QUERY_SENSORS` prints every sensor slot: the toolhead sensor, each dock (`Dock T0`..`Dock Tn`), any `[filament_switch_sensor]` / `[filament_motion_sensor]`, and the probe:

```
// Dragons Den sensors:
//   Toolhead Sensor (^PG11): Detected
//   Dock T0 (^PG12): Detected
//   Dock T1 (^PG13): Not Detected
//   Dock T2: not configured
//   Filament runout: Detected
//   Probe: Not Detected (last QUERY_PROBE)
```

`Detected` means triggered (a hotend seated, filament present), `Not Detected` open. A switched-off sensor shows `disabled`, a slot without a pin `not configured`. The probe's state is the one from its last `QUERY_PROBE`; `DD_QUERY_SENSORS PROBE=1` runs one first.

`dock_sensor_pin_t0`..`dock_sensor_pin_t<n>` in `[dragons_den]` still work. A `dock_sensor_pin` in `[dd_tool Tn]` wins, and `DD_SET_CONFIG` moves pins there.

Behaviour:

- **Automatic tool detection.** Whenever a pin changes, the plugin works out the attached tool. If the toolhead sensor is triggered and exactly one dock reports empty, that tool is the active one. This also works when you put a hotend on by hand without a tool-change command: its G-code offset and tuning are applied, and it is saved as the active tool. Taking a hotend off by hand (not printing) sets the active tool to none.
- **Checked tool changes.** After docking, the toolhead must report empty and the tool's dock seated. After a pickup, the toolhead must report a hotend and the dock empty. Otherwise the command stops with an error, and the active tool keeps its last confirmed state. A tool change also refuses to start while the sensors contradict the active tool.
- **Detachment while printing.** If the toolhead sensor opens during a print without a tool change, the plugin:
  - marks the tool **Detached** and reports it with `!!` in the console
  - shows a prompt
  - runs `PAUSE` plus `detach_gcode` (only `detach_gcode` with `pause_on_detach: False`)

  Push the hotend back on: it is detected and the error clears. Check the print, then `RESUME`. `DD_SET_ACTIVE_TOOL` clears the error too.
- **Builds without dock sensors** set `dock_sensors_enabled: False`, or switch off **Enable Dock Sensors** in the panel.
  - Klipper then starts without registering any dock sensor pins, even if they are still in the config.
  - The toolhead sensor, if fitted, still confirms attach and detach, failed pickups, and hotends lost mid-print.
  - The active tool comes from tool changes, `DD_SET_ACTIVE_TOOL` and the saved state.
  - A hotend pushed on by hand can't be identified. The indicator shows `Error` until you choose the tool with **Active Tool Override** (or `DD_SET_ACTIVE_TOOL TOOL=n`).
- **Calibration wizards.** The plugin ignores sensor changes while a wizard runs, because you swap tools by hand there. It re-checks the sensors when the wizard ends.

`printer.dragons_den` reports:
- `tool_state`: `attached`, `none`, `detached`, or `unknown` (the sensors can't identify the hotend or contradict the active tool)
- `detected_tool`
- `sensors`: `toolhead` and `docks.T0`..`Tn` as `true`/`false`, or `null` when no pin is configured (or the sensor is switched off)
- `sensor_list`: every sensor slot as the Sensors card shows it (`name`, `pin`, `configured`, `enabled`, `detected`)

Without sensors, the active tool is whatever the last tool change or `DD_SET_ACTIVE_TOOL` set.

## Tool change sequence

A tool change is two fixed sequences: **docking** (drop-off) of the attached hotend, then **undocking** (pick-up) of the next one. Every step is a separate move, and the plugin waits for the motion queue to finish (`toolhead.wait_moves()`) after each one, so no step starts before the previous move or extruder lock/unlock has finished.

Before any motion the plugin checks that both docks are calibrated, inside the [front dock zone](#front-dock-zone-front_dock_max_y) and in front of [`safe_y`](#safe-y-collision-avoidance-safe_y), [homes if needed](#automatic-homing-and-leveling), saves the G-code state and lifts Z by `z_hop`.

**Docking / drop-off** of the attached hotend `Ti` (defaults in brackets):

| Step | Move | Position |
|---|---|---|
| 1 | **Move to `safe_y`:** Y only, before anything moves in X or Z | `Y = safe_y` |
| 2 | **Align and enter:** X to `dock_x` (and Z to `dock_z` on a floating gantry) at `safe_y`, then `-Y` to the dock entry | `dock_x`, `safe_y` → `dock_y` |
| 3 | **Push in**, only with `dock_extra_y` > 0: `-Y` to seat the hotend | `dock_y - dock_extra_y` |
| 4 | **Slide into the dock lock:** X by `dock_x_travel` [-5 mm] | `dock_x - 5` |
| 5 | **Unlock:** retract `lock_retract_dist` [3 mm] on the shared extruder | E `-3` |
| 6 | **Pull back** straight `+Y` | `Y = safe_y` |
| 7 | **Lock the extruder:** extrude `lock_engage_dist` [0.5 mm] | E `+0.5` |
| 8 | Next hotend chosen: undock it. None (`DD_STOW_HOTEND`, `DD_SELECT_TOOL TOOL=-1`, `DD_TEST_DOCK`): park at the bed center | `X_center`, `Y_center` |

**Undocking / pick-up** of the next hotend `Tj`:

| Step | Move | Position |
|---|---|---|
| 1 | **Move to `safe_y`:** Y only, before anything moves in X or Z | `Y = safe_y` |
| 2 | **Align and stop short:** X to the locked slot `dock_x + dock_x_travel` (and Z to `dock_z`) at `safe_y`, then `-Y` into the dock, stopping `undock_pre_entry_offset` [5 mm] before the entry (no `dock_extra_y` yet) | `dock_x - 5`, `safe_y` → `dock_y + 5` |
| 3 | **Unlock** while 5 mm short: retract `lock_retract_dist` [3 mm] so the locking pin clears | E `-3` |
| 4 | **Complete the entry:** `-Y` the rest of the way, with `dock_extra_y`, so the hotend seats fully onto the toolhead | `dock_y - dock_extra_y` |
| 5 | **Slide to the dock unlock:** X back by `abs(dock_x_travel)` [+5 mm] | `dock_x` |
| 6 | **Pull back** straight `+Y` | `Y = safe_y` |
| 7 | **Lock the extruder:** extrude `lock_engage_dist` [0.5 mm] to lock the hotend onto the toolhead | E `+0.5` |
| 8 | **Offsets and return:** set `Tj`'s offsets (`SET_GCODE_OFFSET X=offset_x Y=offset_y Z=offset_z`, until now `0, 0, 0`), pressure advance and retraction, then go back to the position saved before the swap | saved X, Y, Z |

The toolhead crosses the printer in X only along `safe_y`, and moves toward and away from the docks only in straight Y lines (plus the 5 mm slide inside the dock), so it stays clear of the dock bar and the parked hotends.

### Offsets during docking: always `0, 0, 0`

The nozzle offsets (`offset_x/y/z`) belong to printing with an attached hotend. They never touch the dock positions, `safe_y`, `dock_extra_y`, `dock_x_travel` or calibration results:

- **Before any dock or undock motion** the plugin sets the G-code offset to zero: `SET_GCODE_OFFSET X=0 Y=0 Z=0 MOVE=0`, and waits for it. That happens at the start of every tool change, `DD_STOW_HOTEND` / `DD_HOTEND_DROPOFF` (also with nothing attached), `DD_TEST_DOCK` and the calibration wizards (`DD_CALIBRATE_DOCKS`, `DD_CALIBRATE_OFFSETS`, `DD_PAPER_TEST`).
- **During docking and undocking** it stays `0, 0, 0`. The dock moves are toolhead moves in machine coordinates and never add an offset, so they are identical whatever offsets the hotends have.
- **Only after undocking**, with the new hotend locked and back at `safe_y`, its offsets are set: `SET_GCODE_OFFSET X=<offset_x> Y=<offset_y> Z=<offset_z> MOVE=0`. This is absolute, not added to the previous hotend's. Then the toolhead returns to the saved position.
- **No hotend attached afterwards** (stow, park-only change, test dock): the offset stays `0, 0, 0`.

| Change | Offset sequence |
|---|---|
| Nothing attached → `Tj` | `0,0,0` → undock `Tj` → `Tj`'s offsets |
| `Ti` → `Tj` | `0,0,0` → dock `Ti` → undock `Tj` → `Tj`'s offsets |
| `DD_STOW_HOTEND` | `0,0,0` → dock `Ti` (if attached) → park, stays `0,0,0` |

When a wizard finishes, the attached hotend's offset is set again. A hotend attached or removed by hand (sensor detection) gets its offset set, or `0, 0, 0`, the same way. Two calibration moves do use a tool's offset: the paper test and the offset wizard's target move. They put each nozzle over the same bed spot to measure it. They are measurement targets, and the stored dock positions and reference never include an offset.

**No Z moves between the two.** In a direct swap the toolhead stays at the lifted Z (the `z_hop` plane) from the start of docking to the end of undocking. On a floating gantry the only Z move between them is from one dock's `dock_z` straight to the next one's.

**Where the toolhead ends up.**
- **A swap to a hotend** (`T0`..`Tn`, `DD_SELECT_TOOL` / `DD_CHANGE_TOOL TOOL=n`): the position at the start of the swap (`saved_x`, `saved_y`, `saved_z`) is recorded, and after step 8 the toolhead goes back there with the new hotend's offsets applied, so the **new nozzle is where the old one was**. It moves X/Y at the lifted Z (via `safe_y`, X along it, a target in front of it reached with a last straight Y move), then Z down last. Printing or not, the next G-code continues from there.
- **No hotend picked up** (`DD_STOW_HOTEND`, `DD_SELECT_TOOL TOOL=-1`, `DD_TEST_DOCK`), or a swap that had to [home first](#automatic-homing-and-leveling) (there is no position from before it): park at the **bed center** (`X_center`, `Y_center`).

Then the G-code state is restored, and the plugin waits for the new hotend's heater if it was heating. With sensors, the toolhead must read empty and the dock seated after docking, and the reverse after undocking; otherwise the change stops with an error.

Per docking and undocking the extruder moves `-lock_retract_dist + lock_engage_dist`: with the defaults, 2.5 mm back. Set both to match your lock mechanism.

If a hotend's heater is below `min_extrude_temp`, its extruder moves use `FORCE_MOVE` (needs `[force_move]` `enable_force_move: True`).

```ini
# EXAMPLE - [dragons_den]
dock_x_travel: -5.0       # X slide into the dock lock (undocking slides back)
lock_retract_dist: 3.0    # unlock (both sequences)
lock_engage_dist: 0.5     # lock, once back at safe_y (both sequences)
dock_extra_y: 0.0         # extra -Y past the entry point
safe_y: 100               # entry / exit line; unset: deepest dock Y + clear_y_dist
```

## Safe Y (collision avoidance): `safe_y`

`safe_y` is a Y line behind the dock bar and the parked hotends. It keeps every sideways move away from them:

- **Gate:** every drop-off and every pick-up (tool changes, `DD_TEST_DOCK`, the wizard's verification dock) starts with a move **in Y only** to `safe_y`. The plugin waits for it to finish (`wait_moves()`) before anything moves in X or Z.
- **Pull-back:** both sequences also pull straight back out of the dock to `safe_y`.
- **X only behind it:** the toolhead travels in X only at `safe_y` or further back. In front of `safe_y` it moves only straight in Y, plus the `dock_x_travel` slide inside the dock itself. That also goes for the park at the bed center and the return to the print afterwards.
- The Z hop at the start of a tool change (a lift only) comes before the gate, so the nozzle is clear of the print while it moves in Y.

**Value.** Unset (default), it is the deepest dock's Y plus `clear_y_dist`: with docks at `Y=10` and `clear_y_dist: 70`, `safe_y` is 80. Set it further back when the parked hotends stick out more than `clear_y_dist`, or when other things in front (a purge bucket, a camera) need room:

```ini
# EXAMPLE - [dragons_den]
front_dock_max_y: 60
safe_y: 100
```

**Checks**, at startup and when you save it (Settings → Toolhead, `DD_SET_CONFIG SAFE_Y=100`, `SAFE_Y=none` for automatic):
- inside the Y axis (`position_min` to `position_max`)
- greater than `front_dock_max_y`, when that is set
- behind every saved dock (`safe_y` > each `dock_y`); a dock calibrated or set at or behind `safe_y` is refused before a tool change moves

## Automatic homing and leveling

A tool change (`T0`..`Tn`, `DD_SELECT_TOOL`), `DD_TEST_DOCK` or the wizard's verification dock on a printer that isn't homed doesn't stop with "home first". Instead the plugin:

1. runs `G28` and waits for it to finish
2. runs the leveling of `auto_home_leveling` and waits:
   - `auto` (default): `Z_TILT_ADJUST` if `printer.cfg` has `[z_tilt]`, `QUAD_GANTRY_LEVEL` if it has `[quad_gantry_level]`, otherwise nothing
   - `z_tilt` / `quad_gantry_level`: that one (Klipper refuses to start if the section is missing)
   - `none`: no leveling
3. after a leveling, runs `G28 Z` again, because leveling moves the gantry and the Z home position with it (as Klipper's and Voron's guides recommend)
4. carries on with the tool change

A homed printer is not homed again. Set it in Settings → Toolhead or `dragonsnest.cfg`:

```ini
# EXAMPLE - [dragons_den]
auto_home_leveling: quad_gantry_level
```

Homing Z needs whatever your Z endstop or probe needs: a hotend on the toolhead if the nozzle (or a probe that works with any hotend) is your Z endstop.

## Manual offsets: `probe_type: no_probe`

Every `[dd_tool Tn]` section holds its nozzle offset from T0 as `offset_x`, `offset_y`, `offset_z` (mm). They are always written, `0` until calibrated or set, and T0 is the `0, 0, 0` reference.

Without a calibration probe, set `probe_type: no_probe` and enter the offsets yourself:

```ini
# EXAMPLE - dragons-den/dragonsnest.cfg
[dragons_den]
probe_type: no_probe

[dd_tool T1]
offset_x: 0.42
offset_y: -0.18
offset_z: 0.05
```

- **Editing:** in the file (then `RESTART`), with `DD_SET_OFFSET TOOL=1 X=0.42 Y=-0.18 Z=0.05` (saved at once), or in the panel under Settings → `T1` → Offset from T0.
- **Z only:** `DD_PAPER_TEST` still works and measures `offset_z` with a sheet of paper.
- **What changes:** `DD_CALIBRATE_OFFSETS` starts no wizard; it lists the manual offsets in use and how to change them. The panel hides the probe settings and the **Calibrate Offsets** button, and the Offset Calibration card lists the offsets instead, with **Edit offsets**.
- With a probe type, a tool change to a hotend whose offset is still `0, 0, 0` prints a reminder to calibrate it. With `no_probe` it doesn't, since 0 may be right.

## Front dock zone: `front_dock_max_y`

Dragons Den docks only mount on a dock bar at the **front** of the printer (low Y). `front_dock_max_y` is the largest Y a dock entry point may have: the boundary of the front dock zone.

**Why it exists.** Every tool change drives the toolhead into a dock moving `-Y` and then slides and pulls it out. If a dock position were saved with a rear Y (a mistyped `DD_SET_DOCK`, a wizard run with the toolhead in the wrong place, a corrupt file), a tool change would drive the hotend into whatever sits at the back of the bed. The plugin refuses such a dock instead, before any motion.

**What is checked.** Every dock Y, at each of these points:
- when the calibration wizard measures it (`DD_CALIBRATE_DOCKS`)
- when you set it by hand (`DD_SET_DOCK`, the Dock fields in Settings → `Tn`)
- before every tool change and `DD_TEST_DOCK`, for the saved value

A dock outside the zone stops with `T1 dock Y=… is not on the front dock bar (must be <= 60.000)` and nothing moves.

**The limit.**
- **Not set (default):** the middle of the Y axis. A dock must be strictly in the front half: on a bed with `position_max: 300` for Y, `dock_y < 150`.
- **Set:** the dock Y must be **at most** this value (the limit itself is allowed).

**Examples** with `front_dock_max_y: 60`:
- A dock calibrated at `Y=12` (bolts at the dock bar): accepted.
- A dock at `Y=60`: accepted (inclusive).
- A dock at `Y=60.5` or `Y=250`: refused with the safety error.

**Changing it.**
- **Increase it** (say to `90`) when your dock bar sits deeper into the printer, for example docks mounted further back on the frame, or a printer whose Y axis is short so the front half is too tight. More dock positions are accepted, so the safety margin shrinks.
- **Decrease it** (say to `30`) to tighten the zone to just where your docks really are. A dock measured or typed even a little too far back is then caught.

A good value is your real dock Y plus a few millimetres. `dock_extra_y` moves toward the front (smaller Y), so it never pushes a dock out of the zone; the plugin only checks that `dock_y - dock_extra_y` stays above the Y axis minimum.

```ini
# EXAMPLE - [dragons_den] in dragons-den/dragonsnest.cfg
front_dock_max_y: 60
```

## Dock depth: `dock_extra_y`

The calibration wizard stores the **entry point**: the toolhead position where the tops of the hotend's bolt heads sit **flush with the dock entry holes**, centered on them. You jog to that point and stop; you don't push the hotend into the dock.

`dock_extra_y` (mm, default `0`) is how much further the toolhead then moves `-Y` (toward the front) to seat the bolts fully inside the dock: docking step 3 of the [tool change sequence](#tool-change-sequence) goes to the entry point `dock_y`, then on to `dock_y - dock_extra_y`; undocking stops `undock_pre_entry_offset` short (`dock_y + 5`), unlocks, and only then goes fully in to `dock_y - dock_extra_y` (step 4). Both pull back to `safe_y` from there. The slow verification dock (`DD_TEST_DOCK`, wizard step 4) uses the same moves at `verify_speed`.

```ini
# EXAMPLE - bolts need 2 mm more after the flush point
[dragons_den]
dock_extra_y: 2.0
```

Start with `0` and raise it in small steps while watching `DD_TEST_DOCK`. It applies after a Klipper restart (set it in Settings → Toolhead or with `DD_SET_CONFIG DOCK_EXTRA_Y=2`). The calibrated dock positions stay valid when you change it.

## `printer.cfg` and `moonraker.conf` setup

### `printer.cfg` (example)

1. **Move** your `[extruder]` section and the hotend's `[heater_fan]` from `printer.cfg` into `dragons-den/dragonsnest.cfg`, replacing the examples there. Delete them from `printer.cfg`.
2. Fill in the `[extruder1]`.., `[heater_fan hotend_fan1]`.. and `[dd_tool T1]`.. sections with each further hotend's pins.
3. Add the include. Options left in `printer.cfg` after the include, or in its `SAVE_CONFIG` block, override `dragonsnest.cfg`; `DD_STATUS` and the panel list any that do.

```ini
# EXAMPLE printer.cfg (excerpt)

[include mainsail.cfg]
[include dragons-den/dragonsnest.cfg]   # Dragons Den: [dragons_den], every
                                        # hotend's [extruder*], [heater_fan*]
                                        # and [dd_tool T*] sections

[force_move]
enable_force_move: True                 # lets lock moves run on a cold hotend

[firmware_retraction]                   # optional: per-hotend retraction
retract_length: 0.8
retract_speed: 35

[printer]
kinematics: corexy
max_velocity: 300
max_accel: 3000

# ... steppers, bed, probe, MCUs - but NO [extruder] / hotend [heater_fan]
# here: they live in dragons-den/dragonsnest.cfg
```

Minimum `[dragons_den]` settings (example):

```ini
# EXAMPLE
[dragons_den]
tool_count: 3
kinematics_type: floating_gantry   # or fixed_gantry
probe_type: usb_camera             # or eddy / sexball
```

If you already have `T0`, `T1`, ... macros, remove them, or set `register_t_commands: False` and call `DD_SELECT_TOOL TOOL=n` from your own macros.

### `moonraker.conf` (example)

`install.sh` adds both sections when they are missing, with `path:` set to where you cloned the repository. It keeps a backup as `moonraker.conf.dd-backup`.

```ini
# EXAMPLE moonraker.conf (excerpt)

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

The panel and camera pages talk to Klipper through Moonraker's API. If Moonraker requires authentication, your network must be listed under `trusted_clients` in `[authorization]`.

## Updates through Moonraker

Updates appear in Mainsail or Fluidd under **Machine → Update Manager** as `dragons_den`. Updating runs:

1. Moonraker pulls the new version into `~/dd-plugin`. The symlinks in `~/klipper/klippy/extras/` and `~/moonraker/moonraker/components/` point there, so nothing needs copying.
2. `managed_services: klipper moonraker` makes Moonraker **restart both services**, so the new Klipper module and Moonraker component are loaded.
3. When Klipper is ready, `dragons_den` compares the installed version with the one recorded in `dragons-den/.dd_plugin_version`. The version is the git commit of the checkout, or a hash of the module files if there is no `.git`.
4. If it changed, the plugin **records the new version first and then runs `FIRMWARE_RESTART` once**, so the MCUs and the host resync with the new code. After that restart the versions match, so it can't loop. If the record can't be written, the restart is skipped for the same reason.

Notes:
- The very first start after installing only records the version; `install.sh` already restarted everything.
- A `git pull` plus `install.sh` by hand works the same way.
- `FIRMWARE_RESTART` is never sent while a print is running.
- Set `firmware_restart_on_update: False` in `[dragons_den]` to turn it off.

`install.sh -v` warns when `[update_manager dragons_den]` lacks `managed_services: klipper moonraker`.

## Persistence: `dragons-den/dragonsnest.cfg`

`~/printer_data/config/dragons-den/dragonsnest.cfg` holds **every setting of every hotend**, each one self-contained. **Everything below is an example**: the dock coordinates and offsets are written by the calibration wizards, the pins come from your wiring.

```ini
# EXAMPLE dragons-den/dragonsnest.cfg (abridged)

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
| `DD_PID_TUNE TOOL=n [TEMP=200]` (`DD_PID_CALIBRATE TOOL=n TARGET=t`) | `control`, `pid_Kp`, `pid_Ki`, `pid_Kd` in the hotend's heater section (`[extruder]` / `[extruderN]`). The result is taken out of `SAVE_CONFIG`, so `printer.cfg` can't override it. Mainsail may still show a pending `SAVE_CONFIG`; it only clears an old auto-saved PID |
| `DD_SET_HOTEND` / the panel's Hotends card | heater section: `heater_pin`, `sensor_type`, `sensor_pin`, `min_temp`, `max_temp`, `max_power`, `min_extrude_temp`, `control`, `pid_Kp/Ki/Kd`, `nozzle_diameter`, `filament_diameter`. `[heater_fan <fan>]`: `pin`, `max_power`, `heater_temp`. `[dd_tool Tn]`: `heater`, `fan`, `dock_sensor_pin`, pressure advance, retraction, `standby_temp` |
| `DD_SET_CONFIG` / the panel's Settings card | `[dragons_den]` (dock sensor pins: `[dd_tool Tn]`) |
| any change of the active tool, the T0 reference | the `#~#` block |

How values are written:
- **In place:** an existing line is replaced, a commented-out one is uncommented, a missing one is added at the end of its section, and a missing section is appended. Comments, blank lines and every other section stay as they are.
- **Atomically:** each write goes to a temp file and replaces the original.
- **When they apply:**
  - Docks and offsets apply at once.
  - Hardware values (pins, thermistor, PID, fan) apply after a Klipper restart; the panel then shows **Restart Klipper**.
- **New hotends:** `DD_SET_HOTEND` can create one. Pass `HEATER=extruder2` with `HEATER_PIN`, `SENSOR_TYPE` and `SENSOR_PIN`, plus `FAN_PIN`. Klipper's other required options are filled in with defaults; tune its PID afterwards.

At startup the plugin compares the file with the config Klipper actually runs. Values that `printer.cfg` (read after the include) or its `SAVE_CONFIG` block override are listed by `DD_STATUS`, `printer.dragons_den.config_conflicts` and the panel.

**Older files:**
- Docks and offsets in the old `#~# [tool Tn]` state block are moved into `[dd_tool Tn]` on the next save.
- A `dragonsnest.cfg` directly in the config folder is used (with a warning) until `install.sh` moves it into `dragons-den/`.

## Mainsail panel guide

The **Dragons Den** entry in Mainsail's left sidebar (added through `.theme/navi.json`) opens the panel at `http://<printer>/server/dragons_den/panel`. The **← Mainsail** button returns to the dashboard.

Mainsail runs no custom JavaScript, so the panel is its own page, served by the plugin's Moonraker component. It polls Klipper once a second and sends every action as a G-code command, so everything it does is also available from the console. It takes its colours from Mainsail: Mainsail's light or dark mode and primary colour from Mainsail's saved settings, and your `.theme/custom.css`.

![Panel in a 1600×900 window: the artwork behind the translucent cards](images/panel-background.png)

**Background.** The Dragons Den artwork sits behind the dashboard, centered in the window and scaled to fit it whole (so the emblem and lettering are never cropped), sharp and at about 60% opacity. It stays put while the cards scroll over it. The cards are frosted glass over it: translucent (`rgba(24, 24, 28, .58)`, light cards in Mainsail's light theme), with a slight blur of what is behind them and a thin light border. The artwork shows through and between the cards; text and buttons stay sharp. `install.sh` copies the image from `theme/dragons-den-bg.png` in the repository to `<config>/.theme/dragons-den-bg.png`, and the panel loads it from `/server/files/config/.theme/dragons-den-bg.png`. Without the file (for example after `install.sh -s`) the panel uses the plain background. To use your own picture, replace that file with yours under the same name; `install.sh` overwrites it on every run.

> The screenshots below are generated by `scripts/doc_screenshots.py`. It renders the real panel page in headless Chrome, with the status the real `dragons_den` module reports for a simulated three-hotend printer. The camera image is simulated.

![Whole panel](images/panel-overview.png)

The default layout: **Attached Tool**, **Sensors** and **Tool Control** as three compact cards on the top row, then Hotends across the full width, then Dock Calibration, Offset Calibration and Console. Cards stack like masonry: each takes the height of its content and the next card moves up into the space below a shorter one, so there are no gaps and nothing overlaps. The number of columns follows the window width (one card column per ~300 px, up to four). While a wizard or the paper test waits for you, its card is shown first, across the full width.

The `[dragons_den]` options and each hotend's hardware are in the **Settings** drawer (the gear); see [Settings](#settings).

### Header

The **← Mainsail** button; chips for the Klipper state, the active tool (with its color dot) and the homed axes; the **pencil** that switches [Edit Layout](#edit-layout-move-and-resize-cards) on and off; and the **gear** that opens [Settings](#settings). The panel follows Mainsail's light theme too:

![Light theme](images/panel-light.png)

### Attached Tool

![Attached Tool card](images/card-attached-tool.png)

A compact card, top left:

- **Indicator:** the nozzle icon, the hotend's color dot and a badge with the attached tool (`T0`..`Tn`), `None`, `Detached` (lost during a print) or `Error` (the sensors can't identify the hotend, or contradict the active tool). Next to it, or below it in a narrow card, the status text.
- **Heater and fan chips:** the attached hotend's heater with temperature / target, and its heater fan with speed.

The sensor states moved to the Sensors card next to it.

When a hotend is lost during a print, the card turns red and explains how to recover:

![Hotend detached](images/card-detached.png)

With dock sensors off, a hand-attached hotend can't be identified. **Active Tool Override** appears; pick the tool and press **Set** (`DD_SET_ACTIVE_TOOL`):

![No dock sensors](images/card-no-dock-sensors.png)

### Sensors

![Sensors card](images/card-sensors.png)

Every sensor slot, top right:

- **Toolhead Sensor**, **T0 dock**..**Tn dock** (with the hotend's color dot), then any filament sensors and the probe. Each row shows the pin and the live state: `Detected` (triggered), `Not Detected` (open), `Disabled`, or `Not Configured` (greyed out: no pin set, so you can see the free slots).
- **Query Sensors** runs `DD_QUERY_SENSORS`, which prints the same list in the console.
- **Switches:** one per configured sensor. For the toolhead and dock sensors the switch saves `toolhead_sensor_enabled` / `dock_sensor_enabled` to `dragonsnest.cfg` (`DD_SET_CONFIG`), and applies after a Klipper restart; the card says so while a change is pending. Filament sensor switches use Klipper's `SET_FILAMENT_SENSOR` and apply at once (not saved). The probe has no switch.
- To add a sensor, set its pin: the toolhead pin in Settings → Toolhead, a dock pin in Settings → `Tn`.

### Wizard

While a calibration wizard waits for you, this card mirrors Klipper's action prompt:
- instructions and the live toolhead position
- jog step and jog buttons
- **Accept**, **Motors off** and **Cancel**

The same prompt also shows as Mainsail's or Fluidd's own dialog, so either can be used.

![Dock calibration wizard](images/card-wizard.png)

### Paper Z-Test (TESTZ)

Shown while Klipper's manual probe is active (`DD_PAPER_TEST`, sexball Z). It shows the current Z and the range bisected so far, `TESTZ` steps down and up, **Accept** and **Abort**.

![Paper Z-Test card](images/card-paper-test.png)

### Hotends

![Hotends card](images/card-hotends.png)

- **Table:** one row per hotend (with its color dot) with its heater, live temperature / target, heater fan and fan speed.
- **Set temp:** a target (type it or pick a preset), **Set** and **Off** per hotend: `DD_SET_TEMP TOOL=n TEMP=t`, which changes only that hotend's heater.
- **Configure heater / fan:** the inputs change the hotend's `heater` and `fan` mapping; **Save** sends `DD_SET_HOTEND TOOL=n HEATER=.. FAN=..`.
- **Override alert:** a red alert lists `dragonsnest.cfg` values that `printer.cfg` or its `SAVE_CONFIG` block override:

![Override alert](images/card-conflicts.png)

### Tool Control & Status

![Tool Control card](images/card-tools.png)

- **Tool buttons:** `● T0`..`● Tn` change tool; the active one is highlighted.
- **Stow Active Hotend** docks the attached hotend and parks at the bed center (`DD_STOW_HOTEND`); greyed out while no hotend is attached. **Home All** runs `G28`; **Report Status** runs `DD_STATUS`.
- **Position:** the live toolhead position.
- **Table:** for each tool, its dock sensor state, dock X, Y and offset X, Y, Z (T0 is the reference). Edit them in Settings → `Tn`.
- **Attached tool (no motion):** tells the plugin which hotend is attached without moving (`DD_SET_ACTIVE_TOOL`).

### Dock Calibration

![Dock Calibration card](images/card-docks.png)

- **Calibrate All Docks** runs the wizard for every tool. **Calibrate T0..Tn** calibrates one dock (`DD_CALIBRATE_DOCKS TOOL=n SINGLE=1`).
- **Test Slow Dock** docks the active tool at `verify_speed` (`DD_TEST_DOCK`), including the `dock_extra_y` push.
- The last line shows the front-dock limit and the `+Y` clearance.

### Offset Calibration

![Offset Calibration card, Flip Horizontal on](images/card-offsets.png)

- **Calibrate Offsets** runs the offset wizard for the selected tool. **Paper Z-Test** measures its Z offset only.
- With `probe_type: no_probe` the card shows the manual offsets instead, with **Edit offsets** (Settings → `Tn`); the probe controls are hidden:

![Offset Calibration with no_probe](images/card-offsets-no-probe.png)

- Only the controls for your `probe_type` are shown. For `usb_camera`:
  - the live camera view with a crosshair and a Z focus circle (slider for its size)
  - **Flip Horizontal (X)** / **Flip Vertical (Y)**: mirror the picture (not the crosshair) so the nozzle moves the way the jog buttons say
  - jog in 0.01 / 0.05 / 0.1 / 1 mm steps; the buttons are toolhead axes (`X+ ▶` = toolhead X+)
  - **Save** (`DD_CAMERA_SAVE`), active while the wizard waits at the camera step

  For sexball and eddy, the card shows that probe's instructions instead.

### Console

The last G-code commands and responses (Moonraker's G-code store).

### Edit Layout: move and resize cards

Click the **pencil** in the top bar. It gets a highlighted outline while Edit Layout is on; click it again to finish.

![Edit Layout](images/panel-edit-layout.png)

While it is on, every card has a dashed outline and its title bar shows:
- **Move:** drag the card by its title bar onto another card; it takes that card's place.
- **Width:** `◀` / `▶` make it one column narrower or wider (1 to 4 columns, capped at the columns the window has).
- **Height:** `▼` makes it taller in 80 px steps; `▲` shorter, back to `auto` (fit the content). A card with a fixed height scrolls inside.
- **Corner handle** (bottom right): drag to set width and height in one go.
- The current size shows as `width×height`, e.g. `2×auto` or `1×6`.

When a card grows, the cards below move down to make room, and smaller cards fill the gaps beside it.

**Saving.** Each change is saved to `dragonsnest.cfg` as `panel_layout` in `[dragons_den]` (`DD_SAVE_LAYOUT`, no restart), so every browser shows the same layout; the browser keeps a cached copy for a fast start. **Reset Layout** in Settings → Layout goes back to the default.

```ini
# EXAMPLE - written by the panel: card:width:height (height 0 = auto)
[dragons_den]
panel_layout: indicator:1:0,sensors:1:0,tools:1:0,hotends:3:0,docks:1:0,offsets:2:6,console:2:0
```

### Settings

The **gear** in the top bar opens the Settings drawer. Its tabs:

**Layout:** the cards in order, with `▲` / `▼` and drag-and-drop to reorder them, their sizes, and **Reset Layout**.

![Settings: Layout](images/settings-layout.png)

**Toolhead:** the toolhead settings and persistence, i.e. the `[dragons_den]` options:
- **Common options:** `tool_count`, `kinematics_type`, `dock_x_travel`, `lock_retract_dist`, `lock_engage_dist`, `clear_y_dist`, `dock_extra_y`, `undock_pre_entry_offset`, `front_dock_max_y`, `safe_y`, `probe_start_z`, `probe_type` (including `no_probe`), `auto_home_leveling`.
- **Sensors:** `toolhead_sensor_pin`; the **Enable Dock Sensors** switch, which saves at once; and each tool's dock sensor pin, shown while the switch is on.
- **Probe options:** only the selected probe's.
- **Save to dragonsnest.cfg** writes the visible fields (`DD_SET_CONFIG`). **Revert** reloads them. Values saved but not yet applied stay shown, and the **Restart Klipper** banner appears in Tool Control.

![Settings: Toolhead](images/settings-toolhead.png)

**`T0`..`Tn`:** one tab per hotend, with its color dot. The top line shows the sections it uses (here `[extruder1]`, `[heater_fan hotend_fan1]`, `[dd_tool T1]`):
- **Color:** picker, presets (Red, Green, Black, Purple, Blue, Orange, Yellow, White) and **Clear**. See [Hotend colors](#hotend-colors).
- **Dock entry point:** X, Y (and Z on a floating gantry). **Save dock** sends `DD_SET_DOCK` (front-zone checked); **Calibrate** runs the wizard for this dock.
- **Offset from T0:** X, Y, Z. **Save offset** sends `DD_SET_OFFSET`; **Calibrate** runs the offset wizard. T0 is the reference and has none.
- **Heater & thermistor:** heater pin, `sensor_type`, `sensor_pin`, max power, max temp, `min_extrude_temp`.
- **Temperature:** live temperature / target, a target field with presets, **Set Temp** and **Off** for this hotend only (`DD_SET_TEMP`).
- **PID Calibration:** `pid_Kp`, `pid_Ki`, `pid_Kd`; **Run PID Tune** at a target temperature (default 200 °C, `DD_PID_TUNE`, result saved to the heater section) with a live status; **Save PID to dragonsnest.cfg** for values entered by hand. See [PID tuning](#hotend-temperatures-and-pid-tuning).
- **Hotend fan:** fan pin, `heater_temp`, max power.
- **Tool:** pressure advance, smooth time, dock sensor pin.
- **Save hotend to dragonsnest.cfg** sends only the hardware fields you changed (`DD_SET_HOTEND`). **Reset** reloads them.

![Settings: hotend T1, its PID tune running](images/settings-hotend.png)

### Sidebar entry missing

Mainsail builds its sidebar from its own pages plus the links in `.theme/navi.json`. It finds that file through Moonraker's listing of `config/.theme` **when the page loads**, and each link can be switched off in **Settings → Navigation**. There is no `custom.js` hook. Run on the printer:

```bash
~/dd-plugin/install.sh -v
```

It checks every step and prints a fix for each `FAIL`.
- **Files:** `navi.json` (valid JSON, our entry, SVG-path icon), `custom.css`, `dragons-den-bg.png` (warning only), `dragons-den/dragonsnest.cfg`, the `printer.cfg` include, `[dragons_den]` and `[update_manager dragons_den]` in `moonraker.conf`, and the symlinks.
- **Through Moonraker:** the `config/.theme` listing, `navi.json` served, the panel page, and the Navigation setting.

Then reload Mainsail with Ctrl+Shift+R.

Fluidd has no sidebar extension mechanism. Open the panel URL directly, or use the wizards through Klipper's action prompts.

## Hotend temperatures and PID tuning

Every hotend has its own heater (`[extruder]` for T0, `[extruder1]`..`[extruderN]`), and each can be set on its own.

**Setting a temperature.** These change only that hotend's heater target; every other hotend keeps its own:

```
DD_SET_TEMP TOOL=1 TEMP=240          ; T1 to 240 C
DD_SET_TEMP TOOL=2 TEMP=200 WAIT=1   ; T2 to 200 C, wait until within temp_tolerance
DD_SET_TEMP TOOL=1 TEMP=0            ; T1 off
M104 T1 S240                         ; the same from a slicer (M109 waits)
```

`M104` / `M109` without `T` set the active hotend's heater. In the panel, the Hotends card has a target field (with presets), **Set** and **Off** for every hotend next to its live temperature / target, and each hotend's Settings tab has the same under **Temperature**.

**PID tuning.** `DD_PID_TUNE TOOL=n [TEMP=200] [SAVE=1]`:
1. runs Klipper's `PID_CALIBRATE HEATER=<that hotend's heater> TARGET=<TEMP>` (default 200 °C). The hotend's `[heater_fan]` switches on by itself once the heater passes its `heater_temp`.
2. takes `pid_Kp`, `pid_Ki`, `pid_Kd` from the result and, with `SAVE=1` (default), writes `control: pid` and the three values into **that hotend's heater section** in `dragons-den/dragonsnest.cfg`: `[extruder1]` for T1, and so on. No other section changes.
3. removes the result from `SAVE_CONFIG`, so it isn't also written into `printer.cfg` (which would override `dragonsnest.cfg`).
4. tells you to `RESTART` Klipper (or `FIRMWARE_RESTART`); Klipper loads PID values at startup.

`SAVE=0` only reports the values (and leaves them for `SAVE_CONFIG`). `DD_PID_CALIBRATE TOOL=n TARGET=t` is the older form of `DD_PID_TUNE ... SAVE=1`.

In the panel, each hotend's Settings tab has a **PID Calibration** section: the target temperature (default 200 °C) and **Run PID Tune**, a live status line while the tune runs (hotend, target and current temperature; the buttons are disabled meanwhile) and the last result, and editable `pid_Kp`, `pid_Ki`, `pid_Kd` fields with **Save PID to dragonsnest.cfg** (`DD_SET_HOTEND TOOL=n CONTROL=pid PID_KP=.. PID_KI=.. PID_KD=..`) for values you enter by hand.

```ini
# EXAMPLE - what DD_PID_TUNE TOOL=1 writes, in dragons-den/dragonsnest.cfg
[extruder1]
control: pid
pid_Kp: 21.500
pid_Ki: 1.250
pid_Kd: 92.400
```

## Hotend colors

Give each hotend the color of the filament it is loaded with. The color shows as a dot before the tool number: `● T0`, `● T1`, ...

- **In the panel:** the attached tool, the header chip, the tool buttons, and the Hotends, Tool Control and Sensors tables.
- **Set it** in Settings → `Tn` → Color.
- **On Mainsail's dashboard:** the tool buttons in Mainsail's Extruder panel get the same dot, and the active tool is highlighted. Mainsail builds those buttons from `T<n>` commands and reads the dot from `printer["gcode_macro T<n>"].color`, so the plugin publishes a small status object of that name next to each native `T<n>` command (`color`: hex without `#`, `active`: the attached tool). No Mainsail add-on or JavaScript is needed, and it updates within a second of a change. `mainsail_tool_colors: False` turns this off. If you use your own `[gcode_macro T<n>]` (`register_t_commands: False`), add `variable_color: ""` and `variable_active: False` to them and the plugin keeps those variables up to date.

Colors are hex `RRGGBB` **without `#`**. Klipper reads ` #` as the start of a comment, so `color: #1E88E5` in a config file would be read as an empty value, and G-code drops everything from `#` on. The plugin strips a leading `#` you type, saves the bare value, and the panel adds the `#` back only for display.

```
DD_SET_HOTEND TOOL=1 COLOR=1E88E5
DD_SET_HOTEND TOOL=2 COLOR=orange
DD_SET_HOTEND TOOL=2 COLOR=none        ; remove it
```

Names: `red`, `green`, `black`, `purple`, `blue`, `orange`, `yellow`, `white`. The color is saved in the hotend's section and applies at once, no restart:

```ini
# EXAMPLE
[dd_tool T1]
color: 1E88E5
```

Files from the previous version with `color: "#1e88e5"` still load and are rewritten without the `#` on the next change.

## Slicer configuration (OrcaSlicer and PrusaSlicer)

The slicer sees a Dragons Den printer as one printer with several extruders, `T0`..`Tn`. It only has to:
- know how many hotends there are,
- leave the filament alone at a tool change (Dragons Den does its own dock lock moves),
- send `T<n>` and the hotend temperatures, and call `PRINT_START` / `PRINT_END`.

Nozzle offsets stay at `0` in the slicer: Dragons Den applies each hotend's `offset_x/y/z` itself.

> The pictures below are **illustrations** of the settings pages, with the fields to set marked; they are not screenshots of the slicers. Setting names are from the OrcaSlicer wiki and PrusaSlicer's documentation and can differ slightly between versions.

### Single Extruder Multi Material or multi-tool

All hotends share one extruder stepper, so the profiles below use **Single Extruder Multi Material** (SEMM): one extruder, several filaments. That mode was made for single-nozzle multi-material printers, which unload the filament from the nozzle and load the next one at a change (ramming, cooling moves, parking). Dragons Den changes the whole hotend instead, so **all of those filament moves must be off**:

- ramming off, number of cooling moves `0`, cooling tube position / length, filament parking position and extra loading distance `0`,
- in OrcaSlicer, **Manual Filament Change off**: with it on, Orca leaves out every `T` command and the hotends would never change,
- one nozzle diameter for all hotends (the SEMM profile has one).

**Check the first sliced file** before printing: in the G-code viewer, around each `T<n>` there should be only your tool change G-code, with no long extrusions or retractions of the filament. If your slicer version still adds unload / load moves, use a normal **multi-tool** profile instead: Single Extruder Multi Material off, one extruder per hotend with the same settings, extruder offsets `0`, and "Retraction when tool is disabled" (PrusaSlicer) set small. Klipper toolchanger projects such as StealthChanger use that kind of profile. The custom G-code below is the same for both.

A **wipe / prime tower** is optional. Dragons Den preheats the next hotend while it is still docked and waits for it after the change, so many prints don't need one. Use it if the new nozzle needs priming after sitting in its dock; leave ramming off either way.

### PrusaSlicer

![PrusaSlicer printer, print and filament settings](images/slicer-prusa-printer.png)

1. **Printer Settings › General › Capabilities:** Extruders = the number of hotends (`tool_count`); **Single Extruder Multi Material** on.
2. **Printer Settings › Single extruder MM setup:** cooling tube position / length, filament parking position and extra loading distance `0`; high extruder current off.
3. **Print Settings › Multiple Extruders › Wipe tower:** off, or on only to prime.
4. **Filament Settings › Advanced**, for every filament: number of cooling moves `0`, ramming disabled.

![PrusaSlicer custom G-code](images/slicer-prusa-gcode.png)

**Printer Settings › Custom G-code** (each field on one line as shown; PrusaSlicer accepts `{...}` and `[...]` placeholders):

```
; EXAMPLE - Start G-code: first hotend and every hotend's first-layer temperature
PRINT_START TOOL={initial_tool} BED={first_layer_bed_temperature[initial_tool]} EXTRUDER={first_layer_temperature[initial_tool]} T0_TEMP={first_layer_temperature[0]} T1_TEMP={first_layer_temperature[1]} T2_TEMP={first_layer_temperature[2]}
```

```
; EXAMPLE - End G-code
PRINT_END ; heaters off, DD_STOW_HOTEND, park
```

```
; EXAMPLE - Tool change G-code
M104 S{temperature[next_extruder]} T{next_extruder} ; heat the next hotend
T{next_extruder} ; Dragons Den tool change
```

Use one `T<n>_TEMP` per hotend: with two hotends, leave out `T2_TEMP` (an index the profile doesn't have is an error).

### OrcaSlicer

![OrcaSlicer printer, process and filament settings](images/slicer-orca-printer.png)

1. **Printer settings › Multimaterial › Multimaterial setup:** Extruders = the number of hotends; **Single Extruder Multi Material** on; **Manual Filament Change off**.
2. **Printer settings › Multimaterial › Single extruder multi-material parameters:** cooling tube position / length, filament parking position and extra loading distance `0`.
3. **Process › Multimaterial › Prime tower:** off, or on only to prime (the group appears once the plate uses more than one filament).
4. **Filament › Multimaterial**, for every filament: number of cooling moves `0`, filament ramming off.

![OrcaSlicer machine G-code](images/slicer-orca-gcode.png)

**Printer settings › Machine G-code:**

```
; EXAMPLE - Machine start G-code
PRINT_START TOOL=[initial_tool] BED=[bed_temperature_initial_layer_single] EXTRUDER=[nozzle_temperature_initial_layer[initial_tool]] T0_TEMP=[nozzle_temperature_initial_layer[0]] T1_TEMP=[nozzle_temperature_initial_layer[1]] T2_TEMP=[nozzle_temperature_initial_layer[2]]
```

```
; EXAMPLE - Machine end G-code
PRINT_END ; heaters off, DD_STOW_HOTEND, park
```

```
; EXAMPLE - Change filament G-code
M104 S[nozzle_temperature[next_extruder]] T[next_extruder] ; heat the next hotend
T[next_extruder] ; Dragons Den tool change
```

In Orca, `initial_tool` / `initial_extruder` and `next_extruder` are filament indexes; with one filament per hotend they are the hotend numbers. Orca's G-code editor lists the placeholders your version has.

**About `T` twice:** a slicer may also write its own `T<n>` next to yours. That is harmless: a `T` to the hotend that is already attached does nothing (`T1 already active`).

### `PRINT_START` and `PRINT_END` macros

Put these in `printer.cfg` (or a file it includes). **They are examples:** change the temperatures, the purge line and the leveling to suit your printer.

```ini
# EXAMPLE - PRINT_START for Dragons Den
[gcode_macro PRINT_START]
description: Heat, home, level, pick up the first hotend, purge
gcode:
  {% set tool = params.TOOL|default(0)|int %}
  {% set bed = params.BED|default(60)|float %}
  {% set hotend = params.EXTRUDER|default(220)|float %}
  {% set chamber = params.CHAMBER|default(0)|float %}
  {% set dd = printer.dragons_den %}
  M140 S{bed}                                  ; bed heating
  DD_SET_TEMP TOOL={tool} TEMP={hotend}        ; first hotend heating, in its dock
  {% if 'xyz' not in printer.toolhead.homed_axes %}
    G28
  {% endif %}
  M190 S{bed}
  {% if chamber > 0 and printer['temperature_sensor chamber'] is defined %}
    TEMPERATURE_WAIT SENSOR="temperature_sensor chamber" MINIMUM={chamber}
  {% endif %}
  {% if printer.configfile.settings.quad_gantry_level is defined %}
    QUAD_GANTRY_LEVEL
    G28 Z
  {% elif printer.configfile.settings.z_tilt is defined %}
    Z_TILT_ADJUST
    G28 Z
  {% endif %}
  # Optional: warm the other hotends used in this print (T<n>_TEMP from
  # the slicer) to 40 C below their print temperature. Delete to keep them cold.
  {% for i in range(dd.tool_count) %}
    {% set t = params['T%d_TEMP' % i]|default(0)|float %}
    {% if i != tool and t > 0 %}
      DD_SET_TEMP TOOL={i} TEMP={[t - 40, 0]|max}
    {% endif %}
  {% endfor %}
  T{tool}                                      ; pick up the first hotend
  M109 S{hotend} T{tool}                       ; and wait for its heater
  # Purge line along the rear edge, away from the front dock bar
  {% set y = printer.toolhead.axis_maximum.y - 10 %}
  G90
  G92 E0
  G1 X20 Y{y} Z0.3 F6000
  G1 X120 Y{y} E15 F1500
  G92 E0
```

```ini
# EXAMPLE - PRINT_END for Dragons Den
[gcode_macro PRINT_END]
description: Retract, lift, heaters off, stow the hotend
gcode:
  {% set th = printer.toolhead %}
  {% set z = [th.position.z + 10, th.axis_maximum.z]|min %}
  G91
  G1 E-2 F2400                                 ; retract (shared extruder)
  G90
  G1 Z{z} F600                                 ; lift, inside the Z travel
  {% for i in range(printer.dragons_den.tool_count) %}
    DD_SET_TEMP TOOL={i} TEMP=0                ; every hotend's heater off
  {% endfor %}
  M140 S0                                      ; bed off
  DD_STOW_HOTEND                               ; dock the hotend, park at the bed center
  M107                                         ; part fan off
```

Notes:
- `PRINT_END` turns the heaters off right before `DD_STOW_HOTEND`: the hotend is still hot, so its dock lock moves run as normal extruder moves (below `min_extrude_temp` they would need `FORCE_MOVE`).
- `DD_STOW_HOTEND` docks the hotend with the normal [docking sequence](#tool-change-sequence) and parks at the bed center. With nothing attached it only prints a message, so `PRINT_END` can always call it.
- `T{tool}` homes first if the printer isn't homed ([automatic homing](#automatic-homing-and-leveling)); the explicit `G28` above just does it earlier.
- The purge line is at the rear (`axis_maximum.y - 10`), away from the docks at the front. Keep it out of the front dock zone.

## First-run calibration

Home and test basic motion before you start. Calibrate docks first, then offsets.

### 1. Dock locations: `DD_CALIBRATE_DOCKS`

A prompt opens for each tool, starting at T0 (`TOOL=n` starts at another tool):

1. Attach `Ti` to the toolhead by hand.
2. Jog with the prompt buttons, or press **Motors off** and push the toolhead by hand, until the **tops of the bolt heads sit flush with the dock entry holes**, centered on them. Stop there: don't push the hotend into the dock. Docking adds `dock_extra_y` to seat it (see [Dock depth](#dock-depth-dock_extra_y)).
   - Align X and Y on a fixed gantry; X, Y and Z on a floating gantry.
   - Jogging works before homing: the plugin assumes mid-travel and measures the real position afterwards.
3. Press **Accept**.
   - The toolhead pulls back `clear_y_dist` in `+Y` (out of the front dock; the dock position, and so `safe_y`, isn't known yet), then homes `Y`, `X` (and `Z` on a floating gantry).
   - The plugin counts the motor steps of that whole trip, works out the absolute dock position and saves it to `[dd_tool Ti]`.
   - A position outside the [front dock zone](#front-dock-zone-front_dock_max_y) (the rear half of the bed, or above `front_dock_max_y`) is rejected and not saved. Re-position and press Accept again.

   **Motor skips corrupt the step count. If anything skips or crashes, restart the sequence.**
4. **Run slow verification dock?**
   - **Yes:** at `verify_speed` the toolhead:
     1. moves in Y to `safe_y`
     2. aligns X (and Z) at `safe_y`, then enters the dock moving `-Y` to the entry point
     3. pushes on `dock_extra_y` to seat the bolts
     4. slides X by `dock_x_travel`
     5. retracts `lock_retract_dist` to unlock
     6. pulls straight back to `safe_y`, leaving the tool in its dock
     7. extrudes `lock_engage_dist` to lock, and parks at the bed center
   - **No:** dock the tool by hand.
5. Attach the next tool and press **Continue**.

### 2. Tool offsets: `DD_CALIBRATE_OFFSETS`

Run without arguments to pick a tool, or use `DD_CALIBRATE_OFFSETS TOOL=n`. With `probe_type: no_probe` there is no wizard: set the offsets by hand ([manual offsets](#manual-offsets-probe_type-no_probe)).
- **Reference:** T0 is measured first. Later single-tool runs reuse the stored T0 reference until you change `probe_type`.
- **Tool swaps:** if docks are calibrated and the printer is homed, tools are swapped automatically. Otherwise the wizard asks you to swap by hand.

**sexball**
1. Set `ball_od` (calipers) and `ball_center` in `[dragons_den]`.
2. The nozzle moves above the estimated ball center. Jog, or turn motors off and move by hand, until the nozzle is centered over the ball, then press **OK**. Z lifts `z_hop`, the printer homes Y, X, Z, and the XY position is recorded.
3. Klipper's manual probe opens (the "TESTZ" dialog). Lower the nozzle onto the top of the ball with a paper test and **ACCEPT**. The Z result is saved.

**eddy**
1. Requires `[probe_eddy_current]`. For Z, `eddy_probe_method: tap` (default) needs a Klipper version with eddy tap support.
2. XY: jog the nozzle onto `eddy_xy_target` (a fixed pin or mark) and press **OK**. The printer homes to measure, as with the sexball. An eddy sensor can't locate the nozzle in XY, so this step is manual.
3. Z: every nozzle probes the same bed spot (`eddy_z_point`, adjusted for the tool's XY offset) with `PROBE METHOD=tap`.

**usb_camera**
1. Mount an upward-facing USB camera (crowsnest) and set `camera_position` and `camera_url`.
2. Open the panel's Offset Calibration card, or the standalone page `http://<printer>/server/dragons_den/camera`. That page can also be added in Mainsail as a webcam with service **HTML/iframe**.
3. Pick the tool and press **Calibrate Offsets**. The nozzle moves over the camera.
4. **Check the picture's orientation** (once): press **X+ ▶**; the nozzle should move right on screen. Press **▲ Y+**; it should move up. If it moves the other way, switch on **Flip Horizontal (X)** or **Flip Vertical (Y)** next to the camera view. An upward-facing camera sees the nozzle from below, so its picture is often mirrored. The flips are saved at once (`camera_flip_x` / `camera_flip_y` in `dragonsnest.cfg`, no restart) and apply on the standalone camera page too.
5. Use the jog buttons to center the nozzle on the crosshair, and use Z to focus it to the reference circle.
6. Press **Save**. The plugin computes the offset from T0 and writes it to `offset_x/y/z` in `[dd_tool Tn]`.

The flips mirror only the picture: the crosshair and focus circle stay where they are, and the jog buttons always move the toolhead along the axis they name. The saved offset is the toolhead position minus T0's, in machine coordinates, so it is the same whichever flips are on; they only make the screen agree with the buttons.

**Paper Z-Test (`DD_PAPER_TEST`)** measures only a tool's Z offset, with Klipper's manual probe at `paper_test_point`.
1. Run it for T0 first; that result is the Z reference.
2. Each later tool then gets `offset_z = z(Ti) - z(T0)`; its X/Y offsets stay as they were.

Every nozzle tests the same bed spot, because the tool's XY offset is applied when moving there.

## Configuration reference

### `[dragons_den]`

| Option | Default | Description |
|---|---|---|
| `tool_count` | `2` | Number of tools, `T0`..`T(n-1)`. T0 is the reference (offset 0,0,0) |
| `kinematics_type` | `fixed_gantry` | `fixed_gantry` (Trident: docks store X, Y) or `floating_gantry` (V2.4, SV08: docks store X, Y, Z) |
| `probe_type` | `usb_camera` | `eddy`, `sexball`, `usb_camera` or `no_probe` ([manual offsets](#manual-offsets-probe_type-no_probe)) |
| `auto_home_leveling` | `auto` | After the automatic `G28` of an unhomed tool change: `auto`, `none`, `z_tilt` or `quad_gantry_level` ([details](#automatic-homing-and-leveling)) |
| `dock_x_travel` | `-5.0` | X slide into the dock (undock uses the opposite sign) |
| `lock_retract_dist` | `3.0` | Extruder retract that unlocks, in docking and undocking |
| `lock_engage_dist` | `0.5` | Extruder extrude that locks, at the end of docking and of undocking (once back at `safe_y`) |
| `clear_y_dist` | `70.0` | Sets the automatic `safe_y` (deepest dock Y + `clear_y_dist`) and the calibration wizard's pull-back before it homes. Docking and undocking pull back to `safe_y` |
| `front_dock_max_y` | middle of Y travel | Highest allowed dock Y (inclusive): the [front dock zone](#front-dock-zone-front_dock_max_y) |
| `safe_y` | deepest dock Y + `clear_y_dist` | Y line behind the docks: the first move of every drop-off / pick-up, and X travel only there or further back ([details](#safe-y-collision-avoidance-safe_y)) |
| `undock_pre_entry_offset` | `5.0` | Undocking stops this far before the dock entry (`dock_y + 5`) to unlock, then moves fully in |
| `dock_extra_y` | `0` | Extra `-Y` travel past the calibrated entry point to seat the bolts ([details](#dock-depth-dock_extra_y)) |
| `panel_layout` | (none) | Panel dashboard layout, written by the panel (`DD_SAVE_LAYOUT`) |
| `travel_speed` / `dock_speed` / `verify_speed` | `150` / `50` / `10` | mm/s |
| `z_speed` / `jog_speed` / `lock_speed` | `15` / `50` / `20` | mm/s |
| `z_hop` | `5` | Z lift before a tool change and before calibration homing |
| `shared_extruder` | `extruder` | The one toolhead extruder all hotends share. `extruder:` is the old name and still accepted |
| `wait_for_temp` | `True` | After changing between hotends with different heaters, wait for the new hotend's heater |
| `temp_tolerance` | `2` | °C below target that counts as reached |
| `redirect_temp_commands` | `True` | Send `M104` / `M109` to the active hotend's heater (only when a hotend has its own heater) |
| `register_t_commands` | `True` | Register `T0`..`Tn` |
| `mainsail_tool_colors` | `True` | Publish `gcode_macro T<n>` `color` / `active` for Mainsail's dashboard tool buttons (see [Hotend colors](#hotend-colors)) |
| `firmware_restart_on_update` | `True` | `FIRMWARE_RESTART` once after the plugin was updated (see [Updates](#updates-through-moonraker)) |
| `ball_od` | (none) | sexball: ball diameter from calipers (required for sexball) |
| `ball_center` | (none) | sexball: estimated center `x, y` (ball on the bed) or `x, y, z` |
| `ball_clearance` | `5` | sexball: height above the ball top for approach |
| `eddy_xy_target` | (none) | eddy: fixed XY target used to align each nozzle |
| `eddy_z_point` | (none) | eddy: bed spot each nozzle probes for Z |
| `eddy_probe_method` | `tap` | eddy: sent as `PROBE METHOD=<value>`; empty for plain `PROBE` |
| `probe_start_z` | `5` | eddy: Z height to start probing from |
| `camera_position` | (none) | usb_camera: estimated `x, y, z` with T0 over the lens |
| `camera_url` | `/webcam/?action=stream` | usb_camera: MJPEG stream shown in the panel |
| `camera_circle_px` | `60` | usb_camera: default focus circle radius (stream pixels) |
| `camera_flip_x` / `camera_flip_y` | `False` | usb_camera: mirror the camera picture left-right / top-bottom in the panel (display only, applies at once) |
| `paper_test_point` | bed center | Bed spot `x, y` for `DD_PAPER_TEST` |
| `toolhead_sensor_pin` | (none) | Switch that is triggered while a hotend is seated on the toolhead |
| `toolhead_sensor_enabled` | `True` | `False` keeps the pin but doesn't read the toolhead sensor |
| `dock_sensor_t0_enabled` .. `t<n-1>` | `True` | Older place for a dock's switch; `dock_sensor_enabled` in `[dd_tool Tn]` wins |
| `dock_sensor_pin_t0` .. `t<n-1>` | (none) | Older place for the dock sensor pins; `dock_sensor_pin` in `[dd_tool Tn]` wins |
| `dock_sensors_enabled` | `True` | `False` ignores all dock sensor pins (not registered, not required) |
| `pause_on_detach` | `True` | `PAUSE` when the toolhead loses its hotend during a print |
| `detach_gcode` | (none) | Extra G-code run when a hotend is lost during a print |
| `sensor_settle_time` | `0.3` | Seconds to wait for the sensor pins after a dock or pickup before checking them |
| `nest_file` | `dragons-den/dragonsnest.cfg` next to `printer.cfg` | Path of `dragonsnest.cfg` |

### `[dd_tool T<n>]` (older name: `[dragons_den T<n>]`)

| Option | Default | Description |
|---|---|---|
| `tool_number` | from the section name | Optional; must match `T<n>` |
| `extruder` | `shared_extruder` | Motion extruder; must be the shared extruder |
| `heater` | T0: `extruder`; Tn: `extruder<n>`, else `hotend_t<n>`, else the shared extruder's heater | Heater of this hotend |
| `fan` | `hotend_fan` (T0) / `hotend_fan<n>` when defined | `[heater_fan <name>]` of this hotend; must watch its heater |
| `dock_sensor_pin` | (none) | Switch triggered while this hotend sits in its dock |
| `dock_sensor_enabled` | `True` | `False` keeps the pin but doesn't read this dock's sensor |
| `color` | (none) | Hotend color, hex `RRGGBB` without `#`, shown as a dot before the tool number |
| `dock_x` / `dock_y` / `dock_z` | (written) | Dock entry point, written by `DD_CALIBRATE_DOCKS` (`dock_z` on a floating gantry only) |
| `offset_x` / `offset_y` / `offset_z` | `0` (always written) | Nozzle offset from T0 in mm (0 for T0). Written by the calibration, or set by hand (`no_probe`) |
| `pressure_advance` / `pressure_advance_smooth_time` | shared extruder's values | Applied with `SET_PRESSURE_ADVANCE` on pickup (`smooth_time` is the older name) |
| `retract_length` / `retract_speed` / `unretract_extra_length` / `unretract_speed` | `[firmware_retraction]` values | Applied with `SET_RETRACTION` on pickup |
| `standby_temp` | `0` | Target of this hotend's heater once docked (only when the next hotend uses a different heater) |

## G-code commands

| Command | Description |
|---|---|
| `T0`..`Tn` | Change tool |
| `DD_STOW_HOTEND` / `DD_HOTEND_DROPOFF` | Drop off the attached hotend without picking another up: homes (and levels) first if needed, runs the docking sequence, parks at the bed center; afterwards no hotend is attached (`active_tool` -1). With nothing attached it only reports `No hotend currently attached to stow` |
| `DD_SELECT_TOOL TOOL=n` / `DD_CHANGE_TOOL TOOL=n` | Change tool and return to where the change started; `TOOL=-1` docks the active tool and parks at the bed center |
| `DD_SET_ACTIVE_TOOL TOOL=n` | Tell the plugin which tool is attached (no motion; `-1` = none); also clears a detached-tool error |
| `DD_SET_OFFSET TOOL=n [X=] [Y=] [Z=]` | Set an offset by hand |
| `DD_CALIBRATE_DOCKS [TOOL=n] [SINGLE=1]` | Dock calibration wizard; `SINGLE=1` calibrates only `TOOL` |
| `DD_TEST_DOCK` | Slowly dock the active tool (`verify_speed`, front dock, `+Y` clearance) |
| `DD_CALIBRATE_OFFSETS [TOOL=n]` | Offset calibration wizard; with `no_probe` it lists the manual offsets instead |
| `DD_PAPER_TEST [TOOL=n]` | Z-only offset by manual paper test (T0 first) |
| `DD_CAMERA_SAVE` | Save during usb_camera calibration |
| `DD_SET_CONFIG [OPTION=value ...]` | Write `[dragons_den]` options to `dragonsnest.cfg` (restart to apply), e.g. `DD_SET_CONFIG PROBE_TYPE=eddy EDDY_XY_TARGET=120,130` or `DD_SET_CONFIG DOCK_SENSORS_ENABLED=False DOCK_SENSOR_PIN_T0=none`. Single sensors: `TOOLHEAD_SENSOR_ENABLED`, `DOCK_SENSOR_T<n>_ENABLED`. `=none` unsets an optional value |
| `DD_SET_DOCK TOOL=n X= Y= [Z=]` | Set a dock entry point by hand (checked against `front_dock_max_y`); omitted axes keep their value |
| `DD_SAVE_LAYOUT LAYOUT=...` | Save the panel layout (`card:width:height,...`; `LAYOUT=none` resets it); no restart |
| `DD_QUERY_SENSORS [PROBE=1]` | Print every sensor slot: toolhead, docks, filament sensors, probe, as `Detected` / `Not Detected` / `disabled` / `not configured` |
| `DD_SET_HOTEND TOOL=n [...]` | Change a hotend and save it to its sections. Parameters: `COLOR` (hex `RRGGBB` without `#`, a name, or `none`), `HEATER`, `FAN`, `DOCK_SENSOR_PIN`, `PRESSURE_ADVANCE`, `PRESSURE_ADVANCE_SMOOTH_TIME`, `RETRACT_LENGTH`, `RETRACT_SPEED`, `UNRETRACT_EXTRA_LENGTH`, `UNRETRACT_SPEED`, `STANDBY_TEMP`, `HEATER_PIN`, `SENSOR_TYPE`, `SENSOR_PIN`, `MIN_TEMP`, `MAX_TEMP`, `MAX_POWER`, `MIN_EXTRUDE_TEMP`, `CONTROL`, `PID_KP`, `PID_KI`, `PID_KD`, `NOZZLE_DIAMETER`, `FILAMENT_DIAMETER`, `FAN_PIN`, `FAN_MAX_POWER`, `FAN_HEATER_TEMP`. Quote values with spaces: `SENSOR_TYPE="Generic 3950"`. `DD_SET_TOOL_PARAMS` is the older name |
| `DD_SET_TEMP TOOL=n TEMP=t [WAIT=1]` | Set one hotend's heater target (`0` = off); the other hotends keep theirs |
| `DD_PID_TUNE TOOL=n [TEMP=200] [SAVE=1]` | `PID_CALIBRATE` the hotend's own heater; `SAVE=1` writes `control`/`pid_Kp`/`pid_Ki`/`pid_Kd` into its heater section of `dragonsnest.cfg` (then `RESTART`), `SAVE=0` only reports them |
| `DD_PID_CALIBRATE TOOL=n TARGET=t` | Older form of `DD_PID_TUNE ... SAVE=1` |
| `DD_JOG [X=] [Y=] [Z=]` / `DD_JOG_STEP STEP=` | Wizard jogging |
| `DD_STATUS` | Print docks, offsets, active tool, sensor states, the config file and any overridden values |
| `DD_ABORT` | Close the running wizard |

The plugin's state is available to macros as `printer.dragons_den`. It includes:
- `active_tool`, `tool_state`, `sensors`, `sensor_list`, `docks`, `offsets`
- `shared_extruder`
- `tools.Tn`: each hotend's heater, fan, color, temperatures, tuning and hardware values
- `config_conflicts`, `wizard`, ...

**Renamed:** all commands used to start with `DRAGONS_`. Replace `DRAGONS_` with `DD_` in your macros; `DRAGONS_SAVE_SETTINGS` is now `DD_SET_CONFIG`.

## Troubleshooting and common errors

Errors appear in the console prefixed with `Dragons Den:`. Klipper config errors stop Klipper at startup and are shown in Mainsail's Klipper error panel.

### Startup (config) errors

| Message | Cause | Fix |
|---|---|---|
| `dragons_den: shared_extruder 'X' is not an extruder` | `shared_extruder` names a section that doesn't exist or isn't an `[extruder]` | Set `shared_extruder` to your toolhead's extruder (normally `extruder`) |
| `T1 heater [extruder1] has its own stepper. Hotend heaters must be heater-only sections ...` | `[extruder1]` has `step_pin` / `dir_pin` / `enable_pin` | Delete the stepper options from `[extruder1]`; only `[extruder]` has them |
| Klipper's duplicate-pin error (a pin "used multiple times") | Stepper pins copied into `[extruderN]` | Same: heater-only `[extruderN]` sections |
| `T1 heater 'extruder1' not found (known: ...)` | `heater:` names a heater that isn't defined | Define `[extruder1]` (heater-only), or fix the name |
| `[dd_tool T1] extruder: extruder1 - all hotends share shared_extruder ...` | A tool's `extruder:` isn't the shared extruder | Set `extruder: extruder` and use `heater:` for the hotend's own heater |
| `T2 [heater_fan hotend_fan1] watches extruder1, but T2's heater is extruder2` | Fan mapped to another hotend's heater | Give each hotend its own `[heater_fan]` with `heater: extruderN`, or fix `fan:` |
| `T1 heater_fan 'x' not found` | `fan:` names a missing `[heater_fan]` | Define it or fix the name |
| `[dd_tool T3] is beyond tool_count 3` | A tool section for a tool that doesn't exist | Raise `tool_count` or remove the section |
| `T1 is defined twice: [dd_tool T1] and [dragons_den T1]; keep [dd_tool T1]` | Old and new section names both present | Merge them into `[dd_tool T1]` |
| `[dd_tool T1]: tool_number 2 does not match the section name` | Copy-paste mistake | Fix `tool_number` |
| `Section 'dd_tool T0' is not a valid config section` (Klipper's own) | `klippy/extras/dd_tool.py` isn't linked | Run `install.sh` again |
| `Unable to parse .../dragonsnest.cfg: ...` | The `#~#` state block was edited by hand | Fix or delete the broken `#~#` lines |
| `ball_od (caliper measurement) must be set when probe_type is sexball` | sexball without a ball size | Set `ball_od` |

### Tool change and dock errors

| Message | Cause | Fix |
|---|---|---|
| `not homed: G28, QUAD_GANTRY_LEVEL, G28 Z` (info) | A tool change on an unhomed printer: it homes and levels first | Nothing to fix; set `auto_home_leveling` to change the leveling |
| `homing did not home XYZ` | The automatic `G28` didn't home every axis (homing override, error) | Check your `[homing_override]` / `G28` macro |
| `dragons_den: auto_home_leveling: z_tilt needs a [z_tilt] section` (startup) | Leveling chosen that `printer.cfg` doesn't have | Use `auto` or `none`, or add the section |
| `T2 offset is 0, 0, 0: calibrate it ...` (warning) | Picking up a hotend that was never calibrated | `DD_CALIBRATE_OFFSETS TOOL=2`, or set it by hand; with `probe_type: no_probe` there is no warning |
| `dock for T1 is not calibrated` | No dock coordinates | `DD_CALIBRATE_DOCKS TOOL=1 SINGLE=1` |
| `T1 dock Y=290.000 is not on the front dock bar ...` | A saved, set or measured dock is outside the front dock zone | Recalibrate with the toolhead at the front dock; raise `front_dock_max_y` if your docks really sit further back ([details](#front-dock-zone-front_dock_max_y)) |
| `safe_y 60 must be behind the front dock zone: greater than front_dock_max_y 60` (startup or save) | `safe_y` not behind the front dock zone | Raise `safe_y`, or leave it unset |
| `safe_y 400 is outside the Y axis (0 to 300)` | `safe_y` beyond `position_max` / below `position_min` | Use a value inside the Y travel |
| `safe_y 10 must be behind the T0 dock (Y=10)` / `T1 dock Y=… is not in front of safe_y …` | A dock at or behind `safe_y` | Raise `safe_y` (or unset it), or recalibrate the dock |
| `T1 undock stop Y=22.000 (dock_y + undock_pre_entry_offset) is not in front of safe_y 20 ...` | The 5 mm stop would be behind `safe_y` | Lower `undock_pre_entry_offset` or raise `safe_y` |
| `T1 dock Y=1.000 minus dock_extra_y 2 is -1.000, beyond the Y minimum ...` | `dock_extra_y` would drive past the Y axis minimum | Lower `dock_extra_y`, or recalibrate the dock |
| Hotend not fully seated / lock slide catches | Entry point calibrated with bolts flush, but `dock_extra_y` is 0 or too small | Raise `dock_extra_y` in small steps, check with `DD_TEST_DOCK` |
| `T1 did not dock: the toolhead sensor still reports a hotend ...` | The hotend stayed on the toolhead (dock position, lock not released) | Check the hotend by hand, run `DD_SET_ACTIVE_TOOL`, then `DD_TEST_DOCK` and recalibrate the dock |
| `T1 did not dock: the T1 dock sensor reports empty` | Hotend fell or the dock sensor is wired or inverted wrongly | Check `DD_STATUS` sensor states; add or remove `!` on the pin |
| `T1 was not picked up: the toolhead sensor reports no hotend` / `T1 is still in its dock` | Pickup failed (dock position, lock) | Check by hand, `DD_SET_ACTIVE_TOOL`, recalibrate the dock |
| `sensors report T2 on the toolhead but the active tool is T1 ...` | The sensors disagree with the saved active tool | Fix the hotend by hand, or `DD_SET_ACTIVE_TOOL TOOL=2` |
| `sensors report an unidentified hotend on the toolhead ...` | Toolhead seated but no single empty dock | Check dock sensors (`DD_STATUS`); with dock sensors off, use Active Tool Override |
| `T1 detached from the toolhead ...` (and the print pauses) | The toolhead sensor opened mid-print | Re-attach the hotend (detected automatically), check the print, `RESUME` |
| `extruder is below min_extrude_temp and FORCE_MOVE failed ...` | Lock move on a cold hotend without `[force_move]` | Add `[force_move]` `enable_force_move: True`, or heat the hotend |
| `Extrude below minimum temp` (Klipper's own) | The **active hotend's** heater is cold | Heat the active hotend (`M109 S..` now goes to its heater) |
| `invalid tool 3 (tool_count is 3)` | `T3` or `TOOL=3` on a 3-tool printer | Use `T0`..`T2` or raise `tool_count` |

### Hotend settings and PID

| Message | Cause | Fix |
|---|---|---|
| `invalid heater_pin 'bad pin' (a pin name such as ^PG11 or toolboard:PB5)` | Wrong pin syntax | Use `PIN`, `^PIN`, `!PIN`, `mcu:PIN` |
| `max_power must be <= 1` | Value out of range | 0 < max_power ≤ 1 |
| `new heater [extruder2] needs SENSOR_TYPE, SENSOR_PIN` | Creating a hotend without all heater pins | Pass `HEATER_PIN`, `SENSOR_TYPE`, `SENSOR_PIN` |
| `new [heater_fan hotend_fan2] needs FAN_PIN` | Creating a fan without a pin | Pass `FAN_PIN` |
| `empty color: write it without '#' (COLOR=ff0000) ...` | `COLOR=#ff0000`: G-code drops everything from `#` on | `COLOR=ff0000` or a name |
| `invalid color 'x' (expected #RRGGBB or one of ...)` | Not a hex color or known name (also at startup, for `color:` in the file) | `COLOR=1E88E5`; in the file `color: 1E88E5` |
| A color set in the file doesn't show | `color: #1E88E5`: Klipper reads ` #...` as a comment, so the value is empty | Remove the `#`: `color: 1E88E5` |
| `PID_CALIBRATE gave no result for [extruder1]` | PID calibration was aborted or failed | Run it again; check heater wiring |
| Panel / `DD_STATUS`: `[extruder1] pid_kp: dragonsnest.cfg has 22.2 but Klipper runs 30.0 ...` | `printer.cfg` or its `SAVE_CONFIG` block sets the option again | Delete it from `printer.cfg` / the `#*#` block, `RESTART` |

### Panel and Mainsail

| Symptom | Fix |
|---|---|
| No **Dragons Den** in Mainsail's sidebar | `~/dd-plugin/install.sh -v` (see [Sidebar entry missing](#sidebar-entry-missing)) |
| The sidebar link opens a 404 | Add `[dragons_den]` to `moonraker.conf`, restart Moonraker |
| Panel shows *Not authorized* | Add your network to `trusted_clients` in `[authorization]` |
| Panel shows *dragons_den not loaded* | `[include dragons-den/dragonsnest.cfg]` missing from `printer.cfg`, or Klipper failed to start (check `klippy.log`) |
| A saved setting reverts after a restart | It is set again in `printer.cfg`; see the panel's override alert |
| No artwork behind the panel | `<config>/.theme/dragons-den-bg.png` missing: run `install.sh` (not with `-s`), reload the panel |
| Camera view is black | Check `camera_url` (crowsnest stream) |
| A sensor shows `Not Configured` | No pin set: toolhead pin in Settings → Toolhead, dock pin in Settings → `Tn` (`DOCK_SENSOR_PIN`) |
| A sensor switch flips back / no effect | Toolhead and dock switches apply after a Klipper restart (the Sensors card says so while pending) |
| A sensor reads the wrong way round (`Detected` with no hotend) | Add or remove `!` on its pin |
| No color dots on Mainsail's tool buttons | Set colors first (Settings → `Tn` → Color); reload Mainsail. Your own `T<n>` macros need `variable_color`; check `mainsail_tool_colors` isn't `False` |
| The dashboard layout is lost | It is saved in `dragonsnest.cfg` (`panel_layout`); check that file is writable. **Reset Layout** restores the default |
| Pencil does nothing visible | Edit Layout shows outlines and `◀ ▶ ▲ ▼` on each card title; reload the panel after an update |

### Updates

| Symptom | Fix |
|---|---|
| Update finished but Klipper runs the old code | `managed_services: klipper moonraker` missing in `[update_manager dragons_den]` (`install.sh -v` warns) |
| `FIRMWARE_RESTART` after every start | `dragons-den/.dd_plugin_version` can't be written; the plugin then skips the restart and logs the error. Check permissions of `dragons-den/` |
| No `FIRMWARE_RESTART` wanted | `firmware_restart_on_update: False` |

## Development

```bash
python3 -m pip install pytest
```

```bash
python3 -m pytest
```

The tests mock Klipper's `printer`, `gcode`, `toolhead` (with step-counting steppers), `reactor`, heaters, fans and `configfile`. They cover:
- fixed and floating gantry dock calibration, the front-dock limit and `+Y` clearance
- all three offset modes and the paper Z-test
- tool change kinematics and test docking
- the shared extruder: lock moves and pressure advance, heater mapping and handoff, retraction, `M104`/`M109` redirection
- multi-hotend setups with heater-only `[extruderN]`, `[heater_fan]` checks and `min_extrude_temp` on the active hotend
- `dragons-den/dragonsnest.cfg`: per-hotend sections, in-place writes, migration, `DD_SET_HOTEND`, `DD_PID_CALIBRATE`, override detection
- toolhead and dock sensors, with and without dock sensors
- the update check: `FIRMWARE_RESTART` once after an update, never looping
- `install.sh` (sidebar merge, `dragons-den/` migration, `moonraker.conf` sections), the deployment check, the Moonraker component and the panel
- the pages' JavaScript syntax (`node --check`, skipped without Node.js)

Regenerate the screenshots on this page (needs Google Chrome or Chromium):

```bash
python3 scripts/doc_screenshots.py
```

Repository layout:

```
klippy/extras/dragons_den.py           Klipper module ([dragons_den])
klippy/extras/dd_tool.py               Loads the per-hotend [dd_tool T<n>] sections
dragons-den/dragonsnest.cfg            Config template: [dragons_den] + every hotend's sections
moonraker/dragons_den.py               Moonraker component (serves the pages below)
moonraker/dragons_den_panel.html       Dragons Den control panel (Mainsail sidebar)
moonraker/dragons_den_camera.html      Standalone camera page: live feed, crosshair, jog, Save
mainsail/navi.json, mainsail/custom.css  Mainsail sidebar entry and its styling
scripts/theme_install.py               Merges the sidebar entry into <config>/.theme/
scripts/check_deploy.py                Deployment check (install.sh -v)
scripts/doc_screenshots.py             Renders documentation/images/ (panel)
scripts/slicer_illustrations.py        Renders the slicer setup illustrations
install.sh                             Installer
documentation/                         This guide and its screenshots
tests/                                 pytest suite with Klipper mocks
```
