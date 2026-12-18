"""Tests for klippy/extras/dragons_den.py using mocked Klipper objects."""
import os
import shutil

import pytest

import dragons_den
from fake_klipper import (CommandError, ConfigError, FakeConfig, FakePrinter,
                          make_module)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE = os.path.join(ROOT, "dragons-den", "dragonsnest.cfg")


def nest_path(tmp_path):
    """dragons-den/dragonsnest.cfg next to printer.cfg (folder created)"""
    folder = tmp_path / "dragons-den"
    folder.mkdir(exist_ok=True)
    return folder / "dragonsnest.cfg"

BASE_OPTIONS = {
    'tool_count': 2,
    'kinematics_type': 'fixed_gantry',
    'probe_type': 'usb_camera',
}


def make(tmp_path, new_api=True, ready=True, **options):
    opts = dict(BASE_OPTIONS)
    opts.update(options)
    printer = FakePrinter(str(tmp_path / "printer.cfg"), new_api=new_api)
    den = dragons_den.load_config(FakeConfig(printer, opts))
    printer.send_event("klippy:connect")
    if ready:
        printer.send_event("klippy:ready")
    return printer, den


def read_cfg(path):
    """Parse dragonsnest.cfg the way Klipper would: {section: {opt: val}}"""
    import configparser
    cp = configparser.ConfigParser(inline_comment_prefixes=('#',),
                                   strict=False, interpolation=None)
    cp.read(str(path))
    return {sec: dict(cp[sec]) for sec in cp.sections()}


def restart_from_file(tmp_path, ready=True, setup=None):
    """Start Klipper again from what dragons-den/dragonsnest.cfg holds:
    [dragons_den] and every [dd_tool Tn] section."""
    cfg = read_cfg(nest_path(tmp_path))
    printer = FakePrinter(str(tmp_path / "printer.cfg"))
    if setup:
        setup(printer)
    # Hardware sections of the file: heater-only [extruderN], heater fans
    for sec, opts in cfg.items():
        if sec.startswith("extruder") and sec != "extruder":
            printer.add_extruder(sec, stepper='step_pin' in opts)
        elif sec.startswith("heater_fan "):
            printer.add_heater_fan(sec.split()[1],
                                   [h.strip() for h in opts['heater']
                                    .split(',')])
    printer.configfile.config = cfg
    for sec, opts in cfg.items():
        if sec.startswith("dd_tool "):
            printer.add_object(sec, dragons_den.load_config_prefix(
                FakeConfig(printer, opts, name=sec)))
    opts = dict(BASE_OPTIONS)
    opts.update(cfg.get('dragons_den', {}))
    den = dragons_den.load_config(FakeConfig(printer, opts))
    printer.send_event("klippy:connect")
    if ready:
        printer.send_event("klippy:ready")
    return printer, den


def approx3(values):
    return pytest.approx(list(values), abs=1e-6)


def reload_state(tmp_path):
    return dragons_den.NestStore(str(nest_path(tmp_path))).load()


######################################################################
# Configuration
######################################################################

def test_defaults(tmp_path):
    _, den = make(tmp_path)
    assert den.dock_x_travel == -5.0
    assert den.lock_retract_dist == 3.0
    assert den.clear_y_dist == 70.0
    assert den.state.active_tool == -1
    assert den.nest.path == str(nest_path(tmp_path))


@pytest.mark.parametrize("options", [
    {'probe_type': 'laser'},
    {'kinematics_type': 'delta'},
    {'tool_count': 0},
    {'probe_type': 'sexball'},                  # ball_od missing
    {'ball_center': '1, 2, 3, 4'},
    {'camera_position': '150, 20'},             # needs x, y, z
])
def test_invalid_config(tmp_path, options):
    with pytest.raises(ConfigError):
        make(tmp_path, **options)


def test_t_commands_registered(tmp_path):
    printer, _ = make(tmp_path, tool_count=3)
    for name in ("T0", "T1", "T2"):
        assert name in printer.gcode.handlers
    assert "T3" not in printer.gcode.handlers


def test_t_commands_optional(tmp_path):
    printer, _ = make(tmp_path, register_t_commands='False')
    assert "T0" not in printer.gcode.handlers
    assert "DD_SELECT_TOOL" in printer.gcode.handlers


######################################################################
# dragonsnest.cfg persistence
######################################################################

def test_store_roundtrip(tmp_path):
    path = str(tmp_path / "nest.cfg")
    store = dragons_den.NestStore(path)
    state = dragons_den.NestState()
    state.active_tool = 1
    state.docks = {0: [10., 10., None], 1: [80.5, 11.25, 12.5]}
    state.offsets = {1: [0.125, -0.25, 0.05]}
    state.reference = {'method': 'usb_camera', 'pos': [150., 20., 10.]}
    store.save(state)
    loaded = store.load()
    assert loaded.active_tool == 1
    assert loaded.docks == state.docks
    assert loaded.offsets[1] == approx3(state.offsets[1])
    assert loaded.reference == state.reference
    # Every state line is a comment for Klipper's config parser
    text = open(path).read()
    after = text.split(dragons_den.STATE_MARKER, 1)[1]
    assert all(l.startswith("#") for l in after.splitlines() if l)


def test_store_preserves_user_config(tmp_path):
    path = nest_path(tmp_path)
    shutil.copy(TEMPLATE, str(path))
    original = path.read_text()
    store = dragons_den.NestStore(str(path))
    assert store.load().active_tool == -1
    state = dragons_den.NestState()
    state.active_tool = 0
    store.save(state)
    store.save(state)   # second save replaces the block, does not append
    text = path.read_text()
    assert text.startswith(original.rstrip("\n"))
    assert text.count(dragons_den.STATE_MARKER) == 1
    assert "[dragons_den]" in text


def test_store_follows_symlink(tmp_path):
    real = tmp_path / "real.cfg"
    real.write_text("[dragons_den]\ntool_count: 2\n")
    link = nest_path(tmp_path)
    os.symlink(str(real), str(link))
    state = dragons_den.NestState()
    state.active_tool = 1
    dragons_den.NestStore(str(link)).save(state)
    assert os.path.islink(str(link))
    assert dragons_den.NestStore(str(real)).load().active_tool == 1


def test_corrupt_state_is_config_error(tmp_path):
    nest_path(tmp_path).write_text(
        "[dragons_den]\n\n%s\n#~# [state]\n#~# active_tool = abc\n"
        % dragons_den.STATE_MARKER)
    with pytest.raises(ConfigError):
        make(tmp_path)


def test_state_survives_restart(tmp_path):
    shutil.copy(TEMPLATE, str(nest_path(tmp_path)))
    printer, den = make(tmp_path, tool_count=3)
    g = printer.gcode
    g.run("DD_SET_OFFSET TOOL=2 X=0.5 Y=-0.25 Z=0.1")
    g.run("DD_SET_ACTIVE_TOOL TOOL=2")
    printer2, den2 = make(tmp_path, tool_count=3)
    assert den2.state.active_tool == 2
    assert den2.state.offset(2) == approx3([0.5, -0.25, 0.1])
    assert den2.get_status()['offsets']['T2']['x'] == pytest.approx(0.5)


######################################################################
# Prompts and jogging
######################################################################

def test_dock_prompt_contents(tmp_path):
    printer, _ = make(tmp_path)
    g = printer.gcode
    g.run("DD_CALIBRATE_DOCKS")
    prompts = g.prompts()
    assert prompts[0] == "// action:prompt_begin Dock calibration: T0 (1/2)"
    assert prompts[-1] == "// action:prompt_show"
    assert ("// action:prompt_button Accept|DD_RESPOND ACTION=accept"
            "|primary") in prompts
    assert ("// action:prompt_footer_button Cancel|DD_RESPOND"
            " ACTION=cancel|error") in prompts
    assert any("Motor skips" in p or "motor skips" in p for p in prompts)
    assert not any("DD_JOG Z=" in p for p in prompts)  # fixed gantry


def test_floating_prompt_has_z_jog(tmp_path):
    printer, _ = make(tmp_path, kinematics_type='floating_gantry')
    printer.gcode.run("DD_CALIBRATE_DOCKS")
    assert any("DD_JOG Z=" in p for p in printer.gcode.prompts())


def test_jog_step_rerenders(tmp_path):
    printer, den = make(tmp_path)
    g = printer.gcode
    g.run("DD_CALIBRATE_DOCKS")
    g.raw.clear()
    g.run("DD_JOG_STEP STEP=0.05")
    assert den.jog_step == 0.05
    assert "// action:prompt_button 0.05|DD_JOG_STEP STEP=0.05|primary" \
        in g.prompts()
    assert any("DD_JOG X=-0.05" in p for p in g.prompts())


def test_jog_requires_home_outside_wizard(tmp_path):
    printer, _ = make(tmp_path)
    with pytest.raises(CommandError):
        printer.gcode.run("DD_JOG X=1")


@pytest.mark.parametrize("new_api", [True, False])
def test_unhomed_jog_in_dock_wizard(tmp_path, new_api):
    """Both toolhead.set_position APIs (homing_axes str / tuple)."""
    printer, _ = make(tmp_path, new_api=new_api)
    th = printer.toolhead
    printer.gcode.run("DD_CALIBRATE_DOCKS")
    printer.gcode.run("DD_JOG X=5")
    assert th.homed == {'x', 'y'}          # Z untouched on fixed gantry
    assert th.get_position()[0] == pytest.approx(155.)
    assert any("not homed" in p for p in printer.gcode.prompts())
    with pytest.raises(CommandError):
        printer.gcode.run("DD_JOG Z=1")


######################################################################
# Dock calibration
######################################################################

def test_dock_calibration_fixed_gantry(tmp_path):
    printer, den = make(tmp_path)
    g, th = printer.gcode, printer.toolhead
    g.run("DD_CALIBRATE_DOCKS")
    # User pushes T0 into its front dock entry by hand (unhomed, motors off)
    th.hand_move(x=50., y=10., z=40.)
    g.run("DD_RESPOND ACTION=accept")
    # Pull-back before homing goes +Y (out of the front dock): the assumed
    # mid-travel Y of 150 becomes 150 + 70
    assert th.moves[0][0][1] == pytest.approx(220.)
    homes = [s for s in g.scripts if s.startswith("G28")]
    assert homes == ["G28 Y", "G28 X"]
    assert den.state.docks[0][:2] == pytest.approx([50., 10.])
    assert den.state.docks[0][2] is None
    assert den.state.active_tool == 0
    assert reload_state(tmp_path).docks[0][:2] == pytest.approx([50., 10.])

    # Slow verification dock: Y to safe_y, X, enter -Y, slide, unlock,
    # back to safe_y, lock, park at the bed center
    th.moves.clear()
    th.events.clear()
    g.run("DD_RESPOND ACTION=verify_yes")
    targets = [m[0] for m in th.moves]
    assert [t[:2] for t in targets] == [
        (300., 80.), (50., 80.), (50., 10.), (45., 10.), (45., 10.),
        (45., 80.), (45., 80.), (150., 150.)]      # Y to safe_y first
    assert e_steps(th) == [-3., .5]                # unlock, lock
    assert all(m[1] == den.verify_speed for m in th.moves[:4])
    assert_blocking(th)
    assert den.state.active_tool == -1

    # Next tool, moved by hand after motors off
    g.run("DD_RESPOND ACTION=continue")
    assert den.state.active_tool == 1
    g.run("DD_RESPOND ACTION=motors_off")
    th.hand_move(x=120., y=10.5)
    g.run("DD_RESPOND ACTION=accept")
    assert den.state.docks[1][:2] == pytest.approx([120., 10.5])
    g.run("DD_RESPOND ACTION=verify_no")
    assert any("T1 is still attached" in p for p in g.prompts())
    g.run("DD_RESPOND ACTION=continue")
    assert den._wizard is None
    assert g.raw[-1] == "// action:prompt_end"
    assert den.state.active_tool == 1
    state = reload_state(tmp_path)
    assert sorted(state.docks) == [0, 1]


def test_dock_calibration_floating_gantry(tmp_path):
    printer, den = make(tmp_path, tool_count=1,
                        kinematics_type='floating_gantry')
    g, th = printer.gcode, printer.toolhead
    g.run("DD_CALIBRATE_DOCKS")
    th.hand_move(x=60., y=20., z=30.)
    g.run("DD_RESPOND ACTION=accept")
    assert [s for s in g.scripts if s.startswith("G28")] == \
        ["G28 Y", "G28 X", "G28 Z"]
    assert den.state.docks[0] == pytest.approx([60., 20., 30.])
    assert reload_state(tmp_path).docks[0] == pytest.approx([60., 20., 30.])
    th.moves.clear()
    g.run("DD_RESPOND ACTION=verify_yes")
    targets = [m[0] for m in th.moves]
    assert targets[0][:3] == pytest.approx((300., 90., 0.))    # Y gate first
    assert targets[1][:3] == pytest.approx((300., 90., 30.))   # then rise
    assert targets[2][:3] == pytest.approx((60., 90., 30.))    # X at safe_y
    assert targets[3][:3] == pytest.approx((60., 20., 30.))    # enter -Y
    assert targets[-3][:3] == pytest.approx((55., 90., 30.))   # pull out +Y
    assert targets[-2][:3] == pytest.approx((55., 90., 30.))   # reset lock
    assert targets[-1][:2] == pytest.approx((150., 150.))      # bed center
    assert_blocking(th)
    g.run("DD_RESPOND ACTION=continue")
    assert den._wizard is None


def test_dock_calibration_with_jog_when_homed(tmp_path):
    printer, den = make(tmp_path, tool_count=1)
    g = printer.gcode
    g.run("G28")
    g.run("DD_CALIBRATE_DOCKS")
    g.run("DD_JOG X=-100")
    g.run("DD_JOG_STEP STEP=0.1")
    g.run("DD_JOG Y=-290.3")
    g.run("DD_RESPOND ACTION=accept")
    assert den.state.docks[0][:2] == pytest.approx([200., 9.7])


def test_dock_calibration_rejects_rear_dock(tmp_path):
    """Default limit: dock Y must be below the middle of Y travel (150)."""
    printer, den = make(tmp_path)
    g, th = printer.gcode, printer.toolhead
    g.run("DD_CALIBRATE_DOCKS")
    th.hand_move(x=50., y=290.)
    with pytest.raises(CommandError, match="front dock bar"):
        g.run("DD_RESPOND ACTION=accept")
    assert den.state.docks == {}
    assert reload_state(tmp_path).docks == {}
    # The wizard stays on T0 so the user can re-position and retry
    assert den._wizard['step'] == 'position' and den._wizard['tool'] == 0
    g.run("DD_RESPOND ACTION=motors_off")
    th.hand_move(x=50., y=150.)            # exactly mid-travel: still rear
    with pytest.raises(CommandError, match="must be < 150.000"):
        g.run("DD_RESPOND ACTION=accept")
    g.run("DD_RESPOND ACTION=motors_off")
    th.hand_move(x=50., y=149.)
    g.run("DD_RESPOND ACTION=accept")
    assert den.state.docks[0][:2] == pytest.approx([50., 149.])


def test_front_dock_max_y_option(tmp_path):
    printer, den = make(tmp_path, front_dock_max_y=40)
    g, th = printer.gcode, printer.toolhead
    g.run("DD_CALIBRATE_DOCKS")
    th.hand_move(x=50., y=45.)
    with pytest.raises(CommandError, match="must be <= 40.000"):
        g.run("DD_RESPOND ACTION=accept")
    g.run("DD_RESPOND ACTION=motors_off")
    th.hand_move(x=50., y=40.)             # inclusive limit
    g.run("DD_RESPOND ACTION=accept")
    assert den.state.docks[0][:2] == pytest.approx([50., 40.])


def test_tool_change_rejects_stored_rear_dock(tmp_path):
    printer, den = make(tmp_path)
    den.state.docks = {0: [50., 10., None], 1: [120., 290., None]}
    g = printer.gcode
    g.run("G28")
    g.run("DD_SET_ACTIVE_TOOL TOOL=0")
    printer.toolhead.moves.clear()
    with pytest.raises(CommandError, match="T1 dock Y=290.000"):
        g.run("T1")
    assert printer.toolhead.moves == []     # rejected before any motion
    assert den.state.active_tool == 0


def test_dock_cancel(tmp_path):
    printer, den = make(tmp_path)
    printer.gcode.run("DD_CALIBRATE_DOCKS")
    printer.gcode.run("DD_RESPOND ACTION=cancel")
    assert den._wizard is None
    with pytest.raises(CommandError):
        printer.gcode.run("DD_RESPOND ACTION=accept")


######################################################################
# Tool change kinematics
######################################################################

def assert_blocking(th):
    """Every move of a sequence finishes (wait_moves) before the next"""
    ev = th.events
    for i, e in enumerate(ev):
        if e[0] == 'move':
            assert i + 1 < len(ev) and ev[i + 1] == ('wait',), (i, e)


def e_steps(th, start=0.):
    """Extruder moves (lock / unlock) as relative distances"""
    es = [start] + [m[0][3] for m in th.moves]
    return [round(b - a, 6) for a, b in zip(es, es[1:]) if b != a]


def setup_tools(printer, den, floating=False):
    z = (lambda v: v) if floating else (lambda v: None)
    den.state.docks = {0: [50., 10., z(40.)], 1: [120., 10., z(42.)],
                       2: [190., 10., z(41.)]}
    den.state.offsets = {1: [1., -0.5, 0.2], 2: [-0.3, 0.4, -0.1]}
    printer.gcode.run("G28")
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=0")
    printer.toolhead.manual_move([100., 100., 20.], 100.)
    printer.toolhead.moves.clear()
    printer.toolhead.events.clear()


def test_tool_change_fixed_gantry(tmp_path):
    """The exact docking and two-stage undocking sequences, each move
    finished (wait_moves) before the next, no Z move between them, then
    back to the saved position with the new offsets."""
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    g, th = printer.gcode, printer.toolhead
    # safe_y unset: the deepest dock Y 10 + clear_y_dist 70 = 80
    assert den.get_status()['safe_y_effective'] == 80.
    assert (den.lock_retract_dist, den.lock_engage_dist,
            den.undock_pre_entry_offset) == (3., .5, 5.)
    g.run("T1")                       # saved position: (100, 100, 20)
    D, T, L = den.dock_speed, den.travel_speed, den.lock_speed
    assert th.moves == [
        ((100., 100., 25., 0.), den.z_speed),       # z hop
        # Docking T0
        ((100., 80., 25., 0.), T),                  # 1. Y to safe_y
        ((50., 80., 25., 0.), T),                   # 2. X to dock_x at safe_y
        ((50., 10., 25., 0.), D),                   # 2. -Y to dock entry
        ((45., 10., 25., 0.), D),                   # 4. X -5 into the lock
        ((45., 10., 25., -3.), L),                  # 5. retract 3: unlock
        ((45., 80., 25., -3.), D),                  # 6. +Y back to safe_y
        ((45., 80., 25., -2.5), L),                 # 7. extrude 0.5: lock
        # Undocking T1 (no Z move in between)
        ((45., 80., 25., -2.5), T),                 # 1. Y to safe_y
        ((115., 80., 25., -2.5), T),                # 2. X to the locked slot
        ((115., 15., 25., -2.5), D),                # 2. -Y, stop 5 mm short
        ((115., 15., 25., -5.5), L),                # 3. retract 3: unlock
        ((115., 10., 25., -5.5), D),                # 4. -Y fully in
        ((120., 10., 25., -5.5), D),                # 5. X +5 to dock_x
        ((120., 80., 25., -5.5), D),                # 6. +Y back to safe_y
        ((120., 80., 25., -5.), L),                 # 7. extrude 0.5: lock
        # 8. back to the saved position + T1's offset (1, -0.5, 0.2)
        ((101., 99.5, 25., -5.), T),
        ((101., 99.5, 20.2, -5.), den.z_speed),
    ]
    assert_blocking(th)
    assert g.scripts[-3] == ("RESTORE_GCODE_STATE"
                             " NAME=_dragons_den_toolchange MOVE=0")
    # T1's offset, set absolute, without moving
    assert g.scripts[-2] == ("SET_GCODE_OFFSET X=1.000000 Y=-0.500000"
                             " Z=0.200000 MOVE=0")
    assert g.scripts[-1].startswith(
        "SET_PRESSURE_ADVANCE EXTRUDER=extruder")
    assert den.state.active_tool == 1
    assert reload_state(tmp_path).active_tool == 1
    # T1 -> T2: T2's own offset, absolute (not added to T1's)
    g.run("T2")
    assert g.scripts[-2] == ("SET_GCODE_OFFSET X=-0.300000 Y=0.400000"
                             " Z=-0.100000 MOVE=0")
    assert den.state.active_tool == 2


def test_tool_change_returns_to_saved_position(tmp_path):
    """Printing or not, the new nozzle goes back to where the old one was:
    saved X/Y at safe Z (via safe_y), then Z down to the saved Z, all
    shifted by the offset change."""
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    printer.add_print_stats().state = 'printing'
    g, th = printer.gcode, printer.toolhead
    th.manual_move([180., 140., 12.], 100.)
    th.moves.clear()
    th.events.clear()
    g.run("T1")
    assert th.moves[-3][0][:3] == (120., 80., 17.)     # locked, at safe_y
    assert th.moves[-2][0][:3] == (181., 139.5, 17.)   # XY at safe Z
    assert th.moves[-1][0][:3] == (181., 139.5, 12.2)  # then Z
    assert_blocking(th)
    assert g.offset_cmds[-1] == {'X': '1.000000', 'Y': '-0.500000',
                                 'Z': '0.200000', 'MOVE': '0'}


def test_no_z_move_between_dock_and_undock(tmp_path):
    """Fixed gantry: the only Z moves are the hop and the final return."""
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    th = printer.toolhead
    printer.gcode.run("T2")
    zs = [m[0][2] for m in th.moves]
    assert zs[0] == 25. and zs[-1] == pytest.approx(19.9)   # T2 z -0.1
    assert set(zs[:-1]) == {25.}


def test_undock_two_stage_entry_with_dock_extra_y(tmp_path):
    printer, den = make(tmp_path, tool_count=3, dock_extra_y=2,
                        undock_pre_entry_offset=4)
    setup_tools(printer, den)
    th = printer.toolhead
    printer.gcode.run("DD_SELECT_TOOL TOOL=-1")
    th.moves.clear()
    th.events.clear()
    printer.gcode.run("DD_CHANGE_TOOL TOOL=1")          # alias
    moves = [m[0] for m in th.moves]
    stop = [m[:2] for m in moves].index((115., 14.))    # dock_y + 4
    assert moves[stop + 1][:2] == (115., 14.)           # unlock while short
    assert moves[stop + 1][3] - moves[stop][3] == -3.
    assert moves[stop + 2][:2] == (115., 8.)            # fully in: 10 - 2
    assert moves[stop + 3][:2] == (120., 8.)            # X +5
    assert moves[stop + 4][:2] == (120., 80.)           # back to safe_y
    assert moves[stop + 5][3] - moves[stop + 4][3] == .5
    assert_blocking(th)
    assert den.state.active_tool == 1


def test_undock_stop_must_be_in_front_of_safe_y(tmp_path):
    printer, den = make(tmp_path, tool_count=3, safe_y=20,
                        undock_pre_entry_offset=12)
    setup_tools(printer, den)
    with pytest.raises(CommandError, match="undock stop Y=22.000"):
        printer.gcode.run("T1")
    assert printer.toolhead.moves == []
    printer.gcode.run("DD_SET_CONFIG UNDOCK_PRE_ENTRY_OFFSET=3")
    assert read_cfg(nest_path(tmp_path))['dragons_den'][
        'undock_pre_entry_offset'] == '3'


def test_swap_after_auto_home_parks_at_center(tmp_path):
    """Unhomed: the position after G28 isn't one to go back to"""
    printer, den, _ = unhomed_tools(tmp_path)
    printer.gcode.run("T1")
    assert printer.toolhead.moves[-1][0][:2] == (150., 150.)


def test_park_only_goes_to_bed_center(tmp_path):
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    th = printer.toolhead
    printer.gcode.run("DD_SELECT_TOOL TOOL=-1")
    assert th.moves[-2][0] == (45., 80., 25., -2.5)  # docking step 7
    assert th.moves[-1][0] == (150., 150., 25., -2.5)  # step 8: park
    assert_blocking(th)
    assert den.state.active_tool == -1


def test_tool_change_floating_gantry(tmp_path):
    printer, den = make(tmp_path, tool_count=3,
                        kinematics_type='floating_gantry')
    setup_tools(printer, den, floating=True)
    th = printer.toolhead
    printer.gcode.run("T2")
    zs = [m[0][2] for m in th.moves]
    ys = [m[0][1] for m in th.moves]
    assert zs[:4] == [25., 25., 40., 40.]     # hop, Y gate, rise to dock Z
    assert ys[1] == 80.                       # gate before any Z or X
    # docking T0 at Z 40, then straight to T2's dock Z 41: no Z hop
    # back to the safe plane in between
    between = zs[zs.index(40.):zs.index(41.) + 1]
    assert set(between) == {40., 41.}
    assert zs[-2] == 25.                      # safe Z, then the saved Z
    assert zs[-1] == pytest.approx(19.9)      # + T2's z offset -0.1
    assert den.state.active_tool == 2


def test_tool_change_cold_extruder_uses_force_move(tmp_path):
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    printer.extruder.heater.can_extrude = False
    printer.gcode.run("T1")
    # docking: unlock, lock; undocking: unlock, lock
    assert printer.force_moves == [('extruder', -3.), ('extruder', .5),
                                   ('extruder', -3.), ('extruder', .5)]
    assert all(m[0][3] == 0. for m in printer.toolhead.moves)
    assert_blocking(printer.toolhead)


def test_park_and_pickup_from_empty(tmp_path):
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    g = printer.gcode
    g.run("DD_SELECT_TOOL TOOL=-1")
    assert den.state.active_tool == -1
    assert g.offset_cmds[-1] == {'X': '0.000000', 'Y': '0.000000', 'Z': '0.000000', 'MOVE': '0'}   # nothing attached
    printer.toolhead.moves.clear()
    g.run("T1")
    assert den.state.active_tool == 1
    moves = [m[0][:2] for m in printer.toolhead.moves]
    assert moves[1] == (150., 80.)            # gate: Y to safe_y first
    assert moves[2] == (115., 80.)            # then X, at safe_y


def test_tool_change_errors(tmp_path):
    printer, den = make(tmp_path, tool_count=3)
    g = printer.gcode
    g.run("DD_SET_ACTIVE_TOOL TOOL=0")
    # an uncalibrated dock is refused before anything moves or homes
    with pytest.raises(CommandError, match="dock for T0"):
        g.run("T1")
    assert not [s for s in g.scripts if s.startswith("G28")]
    with pytest.raises(CommandError):
        g.run("DD_SELECT_TOOL TOOL=3")
    printer.toolhead.moves.clear()
    g.run("T0")                       # already active: no motion
    assert printer.toolhead.moves == []


######################################################################
# Offset calibration
######################################################################

def test_offsets_sexball(tmp_path):
    printer, den = make(tmp_path, probe_type='sexball', ball_od=6.35,
                        ball_center="150, 150")
    mp = make_module(dragons_den)
    g, th = printer.gcode, printer.toolhead
    g.run("G28")
    g.run("DD_SET_ACTIVE_TOOL TOOL=0")
    g.run("DD_CALIBRATE_OFFSETS TOOL=1")   # no reference -> T0 first
    assert den._wizard['step'] == 'align' and den._wizard['tool'] == 0
    assert th.get_position()[:3] == pytest.approx([150., 150., 11.35])
    # T0: align by hand, OK, homing measures XY
    g.run("DD_RESPOND ACTION=motors_off")
    th.hand_move(x=150.4, y=149.8)
    g.scripts.clear()
    g.run("DD_RESPOND ACTION=ok")
    assert [s for s in g.scripts if s.startswith("G28")] == \
        ["G28 Y", "G28 X", "G28 Z"]
    assert den._wizard['step'] == 'manual_z'
    assert th.get_position()[:2] == pytest.approx([150.4, 149.8])
    mp.finish([150.4, 149.8, 6.5])                  # paper test ACCEPT
    assert den.state.reference['pos'] == pytest.approx([150.4, 149.8, 6.5])
    # T1: no docks, so the wizard asks for a manual swap
    assert den._wizard['step'] == 'attach' and den._wizard['tool'] == 1
    g.run("DD_RESPOND ACTION=attached")
    assert den.state.active_tool == 1
    g.run("DD_RESPOND ACTION=motors_off")
    th.hand_move(x=151.6, y=149.3)
    g.run("DD_RESPOND ACTION=ok")
    mp.finish([151.6, 149.3, 6.2])
    assert den.state.offsets[1] == pytest.approx([1.2, -0.5, -0.3])
    assert den._wizard['step'] == 'done'
    assert printer.gcode.offset_cmds[-1] == {
        'X': '1.200000', 'Y': '-0.500000', 'Z': '-0.300000', 'MOVE': '0'}
    assert reload_state(tmp_path).offsets[1] == pytest.approx(
        [1.2, -0.5, -0.3])
    g.run("DD_RESPOND ACTION=close")
    assert den._wizard is None


def test_offsets_sexball_manual_probe_abort(tmp_path):
    printer, den = make(tmp_path, probe_type='sexball', ball_od=6.35)
    mp = make_module(dragons_den)
    g = printer.gcode
    g.run("DD_SET_ACTIVE_TOOL TOOL=0")
    g.run("DD_CALIBRATE_OFFSETS TOOL=0")
    g.run("DD_RESPOND ACTION=ok")
    mp.finish(None)
    assert den._wizard is None
    assert den.state.reference is None


def test_offsets_eddy_with_auto_tool_change(tmp_path):
    printer, den = make(tmp_path, probe_type='eddy',
                        eddy_z_point="100, 100")
    probe = printer.add_probe()
    probe.z_for_tool = lambda: {0: 0.40, 1: 0.65}[den.state.active_tool]
    den.state.docks = {0: [50., 10., None], 1: [120., 10., None]}
    g, th = printer.gcode, printer.toolhead
    g.run("G28")
    g.run("DD_SET_ACTIVE_TOOL TOOL=0")
    g.run("DD_CALIBRATE_OFFSETS")
    assert den._wizard['step'] == 'select'
    assert any("All tools|DD_RESPOND ACTION=select TOOL=-1" in p
               for p in g.prompts())
    g.run("DD_RESPOND ACTION=select TOOL=-1")
    assert den._wizard['tool'] == 0 and den._wizard['step'] == 'align'
    g.run("DD_RESPOND ACTION=motors_off")
    th.hand_move(x=100.2, y=99.9)
    g.run("DD_RESPOND ACTION=ok")
    assert probe.calls[-1] == {'METHOD': 'tap'}
    assert den.state.reference['pos'] == pytest.approx([100.2, 99.9, 0.40])
    # T1 picked up automatically (homed + docks known)
    assert den.state.active_tool == 1
    assert "SET_GCODE_OFFSET" in " ".join(g.scripts)
    assert den._wizard['step'] == 'align' and den._wizard['tool'] == 1
    g.run("DD_RESPOND ACTION=motors_off")
    th.hand_move(x=101.0, y=99.4)
    g.run("DD_RESPOND ACTION=ok")
    # T1 probed the same bed spot: z point shifted by its XY offset
    probe_moves = [m[0] for m in th.moves if m[0][2] == pytest.approx(5.)]
    assert any(m[:2] == pytest.approx((100.8, 99.5)) for m in probe_moves)
    assert den.state.offsets[1] == pytest.approx([0.8, -0.5, 0.25])
    assert den._wizard['step'] == 'done'


def test_offsets_eddy_requires_probe(tmp_path):
    printer, _ = make(tmp_path, probe_type='eddy')
    with pytest.raises(CommandError, match="probe_eddy_current"):
        printer.gcode.run("DD_CALIBRATE_OFFSETS")


def test_offsets_usb_camera(tmp_path):
    printer, den = make(tmp_path, tool_count=3,
                        camera_position="150, 20, 10")
    den.state.docks = {0: [50., 10., None], 1: [120., 10., None],
                       2: [190., 10., None]}
    g, th = printer.gcode, printer.toolhead
    g.run("G28")
    g.run("DD_SET_ACTIVE_TOOL TOOL=0")
    g.run("DD_CALIBRATE_OFFSETS TOOL=2")
    assert den._wizard['step'] == 'camera' and den._wizard['tool'] == 0
    assert th.get_position()[:3] == pytest.approx([150., 20., 10.])
    assert any("/server/dragons_den/camera" in p for p in g.prompts())
    g.run("DD_JOG X=0.05")
    g.run("DD_JOG Y=-0.1")
    g.run("DD_JOG Z=0.01")
    g.run("DD_CAMERA_SAVE")
    assert den.state.reference == {'method': 'usb_camera',
                                   'pos': pytest.approx([150.05, 19.9, 10.01])}
    # T2 changed automatically, then moved over the camera
    assert den.state.active_tool == 2
    assert den._wizard['tool'] == 2
    assert th.get_position()[:3] == pytest.approx([150., 20., 10.])
    g.run("DD_JOG X=1")
    g.run("DD_JOG Y=0.5")
    g.run("DD_JOG Z=-0.2")
    g.run("DD_RESPOND ACTION=save")
    assert den.state.offsets[2] == pytest.approx([0.95, 0.6, -0.21])
    status = den.get_status()
    assert status['offsets']['T2']['x'] == pytest.approx(0.95)
    assert status['wizard_step'] == 'done'
    # A later single-tool run reuses the stored T0 reference
    g.run("DD_RESPOND ACTION=close")
    g.run("DD_CALIBRATE_OFFSETS TOOL=1")
    assert den._wizard['tool'] == 1
    assert den.state.active_tool == 1


def test_camera_save_outside_wizard(tmp_path):
    printer, _ = make(tmp_path)
    with pytest.raises(CommandError):
        printer.gcode.run("DD_CAMERA_SAVE")


def test_camera_requires_home(tmp_path):
    printer, den = make(tmp_path, camera_position="150, 20, 10")
    g = printer.gcode
    g.run("DD_SET_ACTIVE_TOOL TOOL=0")
    g.run("DD_CALIBRATE_OFFSETS TOOL=0")
    assert any("Home all|DD_RESPOND ACTION=home" in p
               for p in g.prompts())
    with pytest.raises(CommandError, match="home"):
        g.run("DD_RESPOND ACTION=save")
    g.run("DD_RESPOND ACTION=home")
    assert printer.toolhead.get_position()[:3] == pytest.approx(
        [150., 20., 10.])
    g.run("DD_RESPOND ACTION=save")
    assert den.state.reference['pos'] == pytest.approx([150., 20., 10.])


def test_offset_store_rejects_reference_from_other_method(tmp_path):
    printer, den = make(tmp_path)
    den.state.reference = {'method': 'sexball', 'pos': [0., 0., 0.]}
    assert den._offset_queue(1) == [0, 1]


######################################################################
# DD_ command names
######################################################################

def test_dd_commands_registered(tmp_path):
    printer, _ = make(tmp_path)
    for name in ("DD_SELECT_TOOL", "DD_SET_ACTIVE_TOOL", "DD_SET_OFFSET",
                 "DD_CALIBRATE_DOCKS", "DD_CALIBRATE_OFFSETS", "DD_JOG",
                 "DD_JOG_STEP", "DD_RESPOND", "DD_CAMERA_SAVE", "DD_ABORT",
                 "DD_STATUS", "DD_TEST_DOCK", "DD_PAPER_TEST",
                 "DD_SET_CONFIG"):
        assert name in printer.gcode.handlers, name
    assert not [n for n in printer.gcode.handlers if n.startswith("DRAGONS")]


######################################################################
# Toolhead / dock sensors and automatic tool detection
######################################################################

TH_PIN = "^PG11"
DOCK_PINS = {0: "PG12", 1: "PG13", 2: "PG14"}


def make_sensored(tmp_path, docks=(0, 1, 2), **options):
    opts = {'tool_count': 3, 'toolhead_sensor_pin': TH_PIN}
    for t in docks:
        opts['dock_sensor_pin_t%d' % t] = DOCK_PINS[t]
    opts.update(options)
    printer, den = make(tmp_path, **opts)
    return printer, den, printer.lookup_object('buttons')


def seat(buttons, toolhead=None, docks=()):
    """Set the sensor pins: toolhead True/False, docks {tool: seated}."""
    for tool, seated in dict(docks).items():
        buttons.press(DOCK_PINS[tool], seated)
    if toolhead is not None:
        buttons.press(TH_PIN, toolhead)


def test_sensor_status(tmp_path):
    printer, den, buttons = make_sensored(tmp_path, docks=(0, 1))
    st = den.get_status()
    assert st['sensors'] == {'toolhead': False,
                             'docks': {'T0': False, 'T1': False, 'T2': None}}
    assert st['tool_state'] == 'none' and st['detected_tool'] == -1
    seat(buttons, docks={0: True, 1: True})
    assert den.get_status()['sensors']['docks'] == {
        'T0': True, 'T1': True, 'T2': None}
    printer.gcode.run("DD_STATUS")
    assert "Sensors: toolhead empty | T0 dock seated T1 dock seated" \
        " T2 dock n/a" in printer.gcode.info[-1]


def test_no_sensors_status(tmp_path):
    _, den = make(tmp_path)
    st = den.get_status()
    assert st['sensors'] == {'toolhead': None,
                             'docks': {'T0': None, 'T1': None}}
    assert st['tool_state'] == 'none' and st['detected_tool'] is None


def test_manual_hand_attachment_is_detected(tmp_path):
    printer, den, buttons = make_sensored(tmp_path)
    den.state.offsets = {1: [1., -0.5, 0.2]}
    seat(buttons, docks={0: True, 1: True, 2: True})
    assert den.state.active_tool == -1
    # T1 lifted out of its dock by hand: nothing on the toolhead yet
    seat(buttons, docks={1: False})
    assert den.state.active_tool == -1
    # ... and pushed onto the toolhead
    seat(buttons, toolhead=True)
    assert den.state.active_tool == 1
    assert reload_state(tmp_path).active_tool == 1
    assert den.get_status()['tool_state'] == 'attached'
    assert printer.gcode.offset_cmds[-1] == {
        'X': '1.000000', 'Y': '-0.500000', 'Z': '0.200000', 'MOVE': '0'}
    assert "Dragons Den: T1 detected on the toolhead" in printer.gcode.info
    # Removed by hand again (not printing): no tool, offset back to 0
    seat(buttons, toolhead=False)
    assert den.state.active_tool == -1
    assert den.get_status()['tool_state'] == 'none'
    assert printer.gcode.offset_cmds[-1] == ZERO_OFFSET
    assert "Dragons Den: T1 removed from the toolhead" in printer.gcode.info


def test_hand_swap_between_tools(tmp_path):
    printer, den, buttons = make_sensored(tmp_path)
    seat(buttons, docks={0: True, 1: True, 2: True})
    seat(buttons, docks={2: False}, toolhead=True)
    assert den.state.active_tool == 2
    # T2 back in its dock and T0 attached without the toolhead sensor
    # ever opening (fast swap): the single empty dock decides
    seat(buttons, docks={2: True, 0: False})
    assert den.state.active_tool == 0


def test_ambiguous_sensors_report_unknown(tmp_path):
    printer, den, buttons = make_sensored(tmp_path)
    setup_tools(printer, den)
    den.state.active_tool = -1
    seat(buttons, docks={0: True}, toolhead=True)   # T1 and T2 docks empty
    assert den.state.active_tool == -1
    st = den.get_status()
    assert st['tool_state'] == 'unknown' and st['detected_tool'] == -1
    with pytest.raises(CommandError, match="unidentified hotend"):
        printer.gcode.run("T1")
    # Resolved as soon as one of the docks reports its tool
    seat(buttons, docks={2: True})
    assert den.state.active_tool == 1
    assert den.get_status()['tool_state'] == 'attached'


def test_active_tool_kept_without_its_dock_sensor(tmp_path):
    printer, den, buttons = make_sensored(tmp_path, docks=(0, 1))
    seat(buttons, docks={0: True, 1: True})
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=2")
    seat(buttons, toolhead=True)
    assert den.state.active_tool == 2
    assert den.get_status()['tool_state'] == 'attached'


def printing_with_t1(tmp_path, **options):
    printer, den, buttons = make_sensored(tmp_path, **options)
    stats = printer.add_print_stats()
    setup_tools(printer, den)
    seat(buttons, docks={0: True, 2: True, 1: False}, toolhead=True)
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=1")
    stats.state = 'printing'
    return printer, den, buttons, stats


def test_unexpected_detachment_pauses_print(tmp_path):
    printer, den, buttons, stats = printing_with_t1(tmp_path)
    offsets_before = list(printer.gcode.offset_cmds)
    seat(buttons, toolhead=False)                   # T1 fell off
    assert den.detached is True
    assert stats.state == 'paused'
    assert printer.lookup_object('pause_resume').pauses == 1
    assert "PAUSE" in printer.gcode.scripts
    assert "!! Dragons Den: T1 detached from the toolhead!" \
        in printer.gcode.raw
    st = den.get_status()
    assert st['tool_state'] == 'detached'
    assert st['active_tool'] == 1                   # offsets stay applied
    assert st['prompt']['title'] == "Dragons Den: tool detached"
    assert printer.gcode.offset_cmds == offsets_before
    with pytest.raises(CommandError, match="detached"):
        printer.gcode.run("T0")
    # Re-attached by hand: detected, error cleared
    seat(buttons, toolhead=True)
    assert den.detached is False
    assert den.get_status()['tool_state'] == 'attached'
    assert den.state.active_tool == 1
    assert "Dragons Den: T1 re-attached" in printer.gcode.info
    printer.gcode.run("DD_RESPOND ACTION=close")
    assert den.get_status()['prompt'] is None


def test_detach_gcode_without_pause(tmp_path):
    printer, den, buttons, stats = printing_with_t1(
        tmp_path, pause_on_detach='False', detach_gcode='M117 T lost')
    printer.gcode.register_command('M117', lambda gcmd: None)
    seat(buttons, toolhead=False)
    assert den.get_status()['tool_state'] == 'detached'
    assert "PAUSE" not in printer.gcode.scripts
    assert "M117 T lost" in printer.gcode.scripts
    assert stats.state == 'printing'


def test_detachment_clears_with_set_active_tool(tmp_path):
    printer, den, buttons, stats = printing_with_t1(tmp_path)
    seat(buttons, toolhead=False)
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=-1")
    assert den.get_status()['tool_state'] == 'none'


def simulate_changer(monkeypatch, den, buttons, dock_ok=True, pick_ok=True):
    """Make the sensor pins follow the docking / pickup moves."""
    real_dock, real_pick = den._dock_tool, den._pickup_tool

    def dock(tool, *args, **kwargs):
        real_dock(tool, *args, **kwargs)
        if dock_ok:
            seat(buttons, toolhead=False, docks={tool: True})

    def pick(tool, *args, **kwargs):
        real_pick(tool, *args, **kwargs)
        if pick_ok:
            seat(buttons, docks={tool: False}, toolhead=True)
    monkeypatch.setattr(den, '_dock_tool', dock)
    monkeypatch.setattr(den, '_pickup_tool', pick)


def sensored_tools(tmp_path, monkeypatch, **kwargs):
    printer, den, buttons = make_sensored(tmp_path)
    setup_tools(printer, den)
    seat(buttons, docks={1: True, 2: True}, toolhead=True)
    assert den.state.active_tool == 0
    simulate_changer(monkeypatch, den, buttons, **kwargs)
    return printer, den, buttons


def test_tool_change_verified_by_sensors(tmp_path, monkeypatch):
    printer, den, buttons = sensored_tools(tmp_path, monkeypatch)
    info_before = len(printer.gcode.info)
    printer.gcode.run("T1")
    assert den.state.active_tool == 1
    assert den.get_status()['tool_state'] == 'attached'
    # Sensor changes during the change were expected: no hand-attach logic
    assert not [m for m in printer.gcode.info[info_before:]
                if "detected" in m or "removed" in m]
    assert printer.reactor.now > 100.3                 # waited to settle
    printer.gcode.run("DD_SELECT_TOOL TOOL=-1")
    assert den.state.active_tool == -1
    assert den.get_status()['sensors']['docks'] == {
        'T0': True, 'T1': True, 'T2': True}


def test_tool_change_detects_failed_pickup(tmp_path, monkeypatch):
    printer, den, _ = sensored_tools(tmp_path, monkeypatch, pick_ok=False)
    with pytest.raises(CommandError, match="T1 was not picked up: the"
                       " toolhead sensor reports no hotend and T1 is still"
                       " in its dock"):
        printer.gcode.run("T1")
    assert den.state.active_tool == -1                 # T0 did dock


def test_tool_change_detects_failed_dock(tmp_path, monkeypatch):
    printer, den, _ = sensored_tools(tmp_path, monkeypatch, dock_ok=False)
    with pytest.raises(CommandError, match="T0 did not dock"):
        printer.gcode.run("T2")
    assert den.state.active_tool == 0


def test_test_dock_verified_by_sensors(tmp_path, monkeypatch):
    printer, den, _ = sensored_tools(tmp_path, monkeypatch, dock_ok=False)
    with pytest.raises(CommandError, match="T0 did not dock"):
        printer.gcode.run("DD_TEST_DOCK")


def test_sensors_ignored_during_wizard(tmp_path):
    printer, den, buttons = make_sensored(tmp_path)
    seat(buttons, docks={0: True, 1: True, 2: True})
    printer.gcode.run("DD_CALIBRATE_DOCKS")
    seat(buttons, docks={0: False}, toolhead=True)     # T0 attached by hand
    assert den.state.active_tool == -1                 # wizard owns it
    printer.gcode.run("DD_RESPOND ACTION=cancel")
    assert den.state.active_tool == 0                  # reconciled after


######################################################################
# dock_sensors_enabled
######################################################################

def test_dock_sensors_enabled_by_default(tmp_path):
    printer, den, buttons = make_sensored(tmp_path)
    assert den.dock_sensors_enabled is True
    assert set(buttons.callbacks) == {TH_PIN} | set(DOCK_PINS.values())
    assert den.get_status()['settings']['dock_sensors_enabled'] is True


def test_dock_sensors_disabled_skips_dock_pins(tmp_path):
    printer, den, buttons = make_sensored(tmp_path,
                                          dock_sensors_enabled='False')
    assert set(buttons.callbacks) == {TH_PIN}     # dock pins not registered
    st = den.get_status()
    assert st['sensors']['docks'] == {'T0': None, 'T1': None, 'T2': None}
    assert st['settings']['dock_sensors_enabled'] is False
    # The pin options are still read, so Klipper accepts the config
    assert st['settings']['dock_sensor_pin_t1'] == DOCK_PINS[1]


def test_dock_sensors_disabled_without_toolhead_sensor(tmp_path):
    printer, den = make(tmp_path, dock_sensors_enabled='False',
                        dock_sensor_pin_t0='PG12')
    assert 'buttons' not in printer.objects        # nothing to register
    assert den.get_status()['tool_state'] == 'none'


@pytest.mark.parametrize("enabled", [True, False])
def test_hand_attachment_by_mode(tmp_path, enabled):
    printer, den, buttons = make_sensored(
        tmp_path, dock_sensors_enabled=str(enabled))
    if enabled:
        seat(buttons, docks={0: True, 1: True, 2: True})
        seat(buttons, docks={1: False})
    seat(buttons, toolhead=True)                    # T1 pushed on by hand
    st = den.get_status()
    if enabled:
        assert st['active_tool'] == 1 and st['tool_state'] == 'attached'
    else:
        # Only the toolhead sensor: seated, but which tool is unknown
        assert st['active_tool'] == -1 and st['tool_state'] == 'unknown'
        assert st['detected_tool'] == -1


def test_manual_tracking_without_dock_sensors(tmp_path):
    printer, den, buttons = make_sensored(tmp_path,
                                          dock_sensors_enabled='False')
    den.state.offsets = {2: [0.5, 0., 0.1]}
    seat(buttons, toolhead=True)
    assert den.get_status()['tool_state'] == 'unknown'
    # Active Tool Override in the panel
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=2")
    st = den.get_status()
    assert st['active_tool'] == 2 and st['tool_state'] == 'attached'
    assert reload_state(tmp_path).active_tool == 2
    # The toolhead sensor alone still confirms removal by hand ...
    seat(buttons, toolhead=False)
    assert den.state.active_tool == -1
    assert printer.gcode.offset_cmds[-1] == {'X': '0.000000', 'Y': '0.000000', 'Z': '0.000000', 'MOVE': '0'}
    assert reload_state(tmp_path).active_tool == -1
    # ... and a hand-attached hotend stays unidentified until overridden
    seat(buttons, toolhead=True)
    assert den.get_status()['tool_state'] == 'unknown'
    with pytest.raises(CommandError, match="unidentified hotend"):
        printer.gcode.run("T1")
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=0")
    assert den.get_status()['tool_state'] == 'attached'


def test_tool_changes_without_dock_sensors(tmp_path, monkeypatch):
    printer, den, buttons = make_sensored(tmp_path,
                                          dock_sensors_enabled='False')
    setup_tools(printer, den)
    seat(buttons, toolhead=True)
    assert den.get_status()['tool_state'] == 'attached'
    real_dock, real_pick = den._dock_tool, den._pickup_tool

    def dock(tool, *a, **k):
        real_dock(tool, *a, **k)
        buttons.press(TH_PIN, 0)

    def pick(tool, *a, **k):
        real_pick(tool, *a, **k)
        buttons.press(TH_PIN, 1)
    monkeypatch.setattr(den, '_dock_tool', dock)
    monkeypatch.setattr(den, '_pickup_tool', pick)
    printer.gcode.run("T2")
    assert den.state.active_tool == 2
    assert reload_state(tmp_path).active_tool == 2   # tracked in the nest
    # A pickup that leaves the toolhead empty is still caught
    monkeypatch.setattr(den, '_pickup_tool', real_pick)
    with pytest.raises(CommandError, match="T0 was not picked up: the"
                       " toolhead sensor reports no hotend"):
        printer.gcode.run("T0")
    # Restart: the active tool comes back from dragonsnest.cfg
    seat(buttons, toolhead=True)
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=0")
    printer2, den2, buttons2 = make_sensored(
        tmp_path, dock_sensors_enabled='False', ready=False)
    seat(buttons2, toolhead=True)                   # MCU reports the pin
    printer2.send_event("klippy:ready")             # then the startup check
    assert den2.state.active_tool == 0
    assert den2.get_status()['tool_state'] == 'attached'


def test_set_config_sensor_options_persist(tmp_path):
    nest = nest_path(tmp_path)
    shutil.copy(TEMPLATE, str(nest))
    printer, den = make(tmp_path, tool_count=3)
    printer.gcode.run("DD_SET_CONFIG DOCK_SENSORS_ENABLED=False"
                      " TOOLHEAD_SENSOR_PIN=^PG11"
                      " DOCK_SENSOR_PIN_T0=^PG12"
                      " DOCK_SENSOR_PIN_T1=!toolboard:PB5")
    cfg = read_cfg(nest)
    section = cfg['dragons_den']
    assert section['dock_sensors_enabled'] == 'False'
    assert section['toolhead_sensor_pin'] == '^PG11'
    # Dock pins live in each hotend's own section
    assert 'dock_sensor_pin_t0' not in section
    assert cfg['dd_tool T0']['dock_sensor_pin'] == '^PG12'
    assert cfg['dd_tool T1']['dock_sensor_pin'] == '!toolboard:PB5'
    # After a restart Klipper loads them: dock pins kept but not used
    printer2, den2 = restart_from_file(tmp_path, ready=False)
    assert den2.dock_sensors_enabled is False
    assert den2.dock_sensor_pins == {0: '^PG12', 1: '!toolboard:PB5'}
    assert set(printer2.objects['buttons'].callbacks) == {'^PG11'}
    # Turn them back on, clear a pin
    printer.gcode.run("DD_SET_CONFIG DOCK_SENSORS_ENABLED=on"
                      " DOCK_SENSOR_PIN_T1=none")
    cfg = read_cfg(nest)
    assert cfg['dragons_den']['dock_sensors_enabled'] == 'True'
    assert 'dock_sensor_pin' not in cfg['dd_tool T1']
    printer3, den3 = restart_from_file(tmp_path, ready=False)
    assert set(printer3.objects['buttons'].callbacks) == {'^PG11', '^PG12'}


@pytest.mark.parametrize("params", [
    "DOCK_SENSORS_ENABLED=maybe", "TOOLHEAD_SENSOR_PIN=PG$1",
    "DOCK_SENSOR_PIN_T0=a:b:c",
])
def test_set_config_rejects_bad_sensor_values(tmp_path, params):
    printer, _ = make(tmp_path)
    with pytest.raises(CommandError):
        printer.gcode.run("DD_SET_CONFIG " + params)


######################################################################
# Shared extruder: one extruder, per-hotend heaters / offsets / tuning
######################################################################

def make_shared(tmp_path, tool_count=3, tools=None, setup=None, **options):
    """make() with [dragons_den T<n>] sections. setup(printer) runs before
    klippy:connect, to add heaters or other printer objects."""
    opts = dict(BASE_OPTIONS, tool_count=tool_count)
    opts.update(options)
    printer = FakePrinter(str(tmp_path / "printer.cfg"))
    if setup:
        setup(printer)
    for tool, values in (tools or {}).items():
        name = "dd_tool T%d" % (tool,)
        printer.add_object(name, dragons_den.load_config_prefix(
            FakeConfig(printer, values, name=name)))
    den = dragons_den.load_config(FakeConfig(printer, opts))
    printer.send_event("klippy:connect")
    printer.send_event("klippy:ready")
    setup_tools(printer, den)
    return printer, den


def hotend_heaters(printer):
    for t in (1, 2):
        printer.add_heater_generic("hotend_t%d" % (t,))


def test_all_tools_use_the_shared_extruder(tmp_path):
    printer, den = make_shared(tmp_path, setup=hotend_heaters)
    printer.add_extruder('extruder1')       # present, but never used
    g = printer.gcode
    g.scripts.clear()
    for tool in (1, 2, 0, 2):
        g.run("T%d" % (tool,))
        assert printer.toolhead.active_extruder == 'extruder'
    scripts = " ".join(g.scripts)
    assert "extruder1" not in scripts
    assert "ACTIVATE_EXTRUDER" not in scripts
    # Every lock move is an E move of the one toolhead extruder
    assert set(e_steps(printer.toolhead)) <= {-3., .5}
    pa = [s for s in g.scripts if s.startswith("SET_PRESSURE_ADVANCE")]
    assert len(pa) == 4
    assert all("EXTRUDER=extruder " in s for s in pa)


def test_shared_extruder_reactivated_and_configurable(tmp_path):
    def setup(printer):
        printer.add_extruder('toolhead_extruder')
    printer, den = make_shared(tmp_path, tool_count=2, setup=setup,
                               shared_extruder='toolhead_extruder')
    printer.toolhead.active_extruder = 'extruder'   # someone switched away
    printer.activations.clear()
    printer.objects['toolhead_extruder'].heater.can_extrude = False
    printer.gcode.run("T1")
    assert printer.activations == ['toolhead_extruder']
    assert printer.force_moves == [('toolhead_extruder', -3.),
                                   ('toolhead_extruder', .5),
                                   ('toolhead_extruder', -3.),
                                   ('toolhead_extruder', .5)]
    assert den.get_status()['shared_extruder'] == 'toolhead_extruder'


def test_legacy_extruder_option_still_works(tmp_path):
    def setup(printer):
        printer.add_extruder('extruder_a')
    _, den = make_shared(tmp_path, tool_count=2, setup=setup,
                         extruder='extruder_a')
    assert den.extruder_name == 'extruder_a'


def test_missing_shared_extruder_rejected(tmp_path):
    with pytest.raises(ConfigError, match="shared_extruder"):
        make_shared(tmp_path, shared_extruder='extruder9')


def test_heater_mapping_defaults(tmp_path):
    def setup(printer):
        printer.add_heater_generic("hotend_t1")
    _, den = make_shared(tmp_path, setup=setup)
    tools = den.get_status()['tools']
    assert tools['T0']['heater'] == 'extruder'      # T0: extruder heater
    assert tools['T1']['heater'] == 'hotend_t1'     # own heater_generic
    assert tools['T2']['heater'] == 'extruder'      # none: shared heater


def test_explicit_heater_and_unknown_heater(tmp_path):
    def setup(printer):
        printer.add_heater_generic("nozzle_b")
    _, den = make_shared(tmp_path, setup=setup,
                         tools={1: {'heater': 'nozzle_b'}})
    assert den.tools[1].heater == 'nozzle_b'
    with pytest.raises(ConfigError, match="heater 'nope' not found"):
        make_shared(tmp_path, tools={1: {'heater': 'nope'}})


def test_tool_section_beyond_tool_count_rejected(tmp_path):
    with pytest.raises(ConfigError, match="beyond tool_count"):
        make_shared(tmp_path, tool_count=2,
                    tools={2: {'pressure_advance': 0.03}})


def test_heater_handoff_between_hotends(tmp_path):
    printer, den = make_shared(tmp_path, setup=hotend_heaters,
                               tools={0: {'standby_temp': 150}})
    heaters = printer.heaters
    heaters.lookup_heater('extruder').target = 240.
    heaters.calls.clear()
    printer.gcode.run("T1")
    # T1 heats while docked, T0 drops to standby once docked, then wait
    assert heaters.calls[:2] == [('hotend_t1', 240., False),
                                 ('extruder', 150., False)]
    assert printer.temp_waits == [('heater_generic hotend_t1', 238.)]
    # T1 -> T2: no standby set, so the docked T1 is turned off
    heaters.calls.clear()
    printer.gcode.run("T2")
    assert heaters.calls[:2] == [('hotend_t2', 240., False),
                                 ('hotend_t1', 0., False)]
    assert printer.temp_waits[-1] == ('heater_generic hotend_t2', 238.)


def test_shared_heater_has_no_handoff(tmp_path):
    printer, den = make_shared(tmp_path)        # every tool on 'extruder'
    printer.heaters.lookup_heater('extruder').target = 230.
    printer.gcode.run("T1")
    assert printer.heaters.calls == []
    assert printer.temp_waits == []


def test_cold_handoff_does_not_heat(tmp_path):
    printer, den = make_shared(tmp_path, setup=hotend_heaters)
    printer.gcode.run("T1")
    assert ('hotend_t1', 0., False) not in printer.heaters.calls
    assert printer.temp_waits == []


def test_wait_for_temp_off(tmp_path):
    printer, den = make_shared(tmp_path, setup=hotend_heaters,
                               wait_for_temp='False')
    printer.heaters.lookup_heater('extruder').target = 240.
    printer.gcode.run("T1")
    assert printer.temp_waits == []
    assert printer.heaters.lookup_heater('hotend_t1').target == 240.


def test_per_tool_pressure_advance(tmp_path):
    printer, den = make_shared(tmp_path, tools={
        1: {'pressure_advance': 0.045, 'smooth_time': 0.03}})
    ext = printer.extruder
    printer.gcode.run("T1")
    assert (ext.pressure_advance, ext.smooth_time) == (0.045, 0.03)
    printer.gcode.run("T2")         # no own value: extruder's config value
    assert (ext.pressure_advance, ext.smooth_time) == (0.025, 0.04)


def test_per_tool_retraction(tmp_path):
    def setup(printer):
        printer.add_firmware_retraction()
    printer, den = make_shared(tmp_path, setup=setup, tools={
        1: {'retract_length': 1.5, 'retract_speed': 40}})
    fw = printer.objects['firmware_retraction']
    printer.gcode.run("T1")
    assert fw.values['retract_length'] == 1.5
    assert fw.values['retract_speed'] == 40.
    printer.gcode.run("T0")
    assert fw.values['retract_length'] == 0.8
    assert fw.values['retract_speed'] == 35.


def test_retraction_skipped_without_firmware_retraction(tmp_path):
    printer, den = make_shared(tmp_path, tools={1: {'retract_length': 1.5}})
    printer.gcode.run("T1")
    assert not any(s.startswith("SET_RETRACTION")
                   for s in printer.gcode.scripts)


def test_offsets_applied_per_hotend_all_tools(tmp_path):
    printer, den = make_shared(tmp_path, setup=hotend_heaters)
    g = printer.gcode
    for tool in (1, 2, 0):
        g.offset_cmds.clear()
        g.run("T%d" % (tool,))
        # 0,0,0 for the swap, then the new hotend's offset, absolute
        assert g.offset_cmds[0] == {'X': '0.000000', 'Y': '0.000000', 'Z': '0.000000', 'MOVE': '0'}
        cmd = g.offset_cmds[-1]
        assert [float(cmd[k]) for k in 'XYZ'] == approx3(
            den.state.offset(tool))


def test_temp_commands_follow_active_hotend(tmp_path):
    printer, den = make_shared(tmp_path, setup=hotend_heaters)
    g, heaters = printer.gcode, printer.heaters
    g.run("DD_SET_ACTIVE_TOOL TOOL=1")
    heaters.calls.clear()
    g.run("M104 S215")
    g.run("M109 S220")
    g.run("M104 T2 S200")
    g.run("M104 T0 S190")       # T0 uses the extruder heater: Klipper's M104
    assert heaters.calls == [('hotend_t1', 215., False),
                             ('hotend_t1', 220., True),
                             ('hotend_t2', 200., False),
                             ('extruder', 190., False)]


def test_temp_commands_untouched_with_shared_heater(tmp_path):
    printer, den = make_shared(tmp_path)
    assert den._orig_temp_cmds == {}


def test_hand_attached_tool_gets_its_tuning(tmp_path):
    printer, den, buttons = make_sensored(tmp_path)
    den.tools[1].pressure_advance = 0.06
    seat(buttons, toolhead=True, docks={0: True, 1: False, 2: True})
    assert den.state.active_tool == 1
    assert printer.extruder.pressure_advance == 0.06


def test_set_tool_params_saves_and_applies(tmp_path):
    printer, den = make_shared(tmp_path, setup=hotend_heaters)
    g = printer.gcode
    g.run("DD_SET_ACTIVE_TOOL TOOL=1")
    g.run("DD_SET_TOOL_PARAMS TOOL=1 PRESSURE_ADVANCE=0.05 STANDBY_TEMP=160"
          " HEATER=hotend_t2")
    assert printer.extruder.pressure_advance == 0.05
    assert den.tools[1].heater == 'hotend_t2'
    text = nest_path(tmp_path).read_text()
    section = text.split("[dd_tool T1]", 1)[1]
    assert "pressure_advance: 0.05" in section
    assert "standby_temp: 160" in section
    assert "heater: hotend_t2" in section
    g.run("DD_SET_TOOL_PARAMS TOOL=1 PRESSURE_ADVANCE=none")
    assert den.tools[1].pressure_advance is None
    assert "#pressure_advance:" in nest_path(tmp_path).read_text()
    with pytest.raises(CommandError, match="heater 'bogus' not found"):
        g.run("DD_SET_TOOL_PARAMS TOOL=1 HEATER=bogus")
    with pytest.raises(CommandError, match="no hotend settings"):
        g.run("DD_SET_TOOL_PARAMS TOOL=1")


def test_bad_tool_section_name(tmp_path):
    printer = FakePrinter(str(tmp_path / "printer.cfg"))
    with pytest.raises(ConfigError):
        dragons_den.load_config_prefix(
            FakeConfig(printer, {}, name="dd_tool hotend"))


######################################################################
# Multi-hotend: [extruder] with the stepper + T0 heater, heater-only
# [extruder1]..[extruderN], one [heater_fan hotend_fan*] per hotend
######################################################################

def multi_hotend(n=3, fans=True):
    """printer.cfg of the documented pattern, for make_shared(setup=)."""
    def setup(printer):
        if fans:
            printer.add_heater_fan('hotend_fan', ('extruder',))
        for t in range(1, n):
            printer.add_extruder('extruder%d' % (t,), stepper=False)
            if fans:
                printer.add_heater_fan('hotend_fan%d' % (t,),
                                       ('extruder%d' % (t,),))
    return setup


def tool_sections(n=3):
    return {t: {'tool_number': t, 'extruder': 'extruder',
                'heater': 'extruder' if t == 0 else 'extruder%d' % (t,),
                'fan': 'hotend_fan' if t == 0 else 'hotend_fan%d' % (t,)}
            for t in range(n)}


def test_multi_hotend_mapping(tmp_path):
    printer, den = make_shared(tmp_path, setup=multi_hotend(),
                               tools=tool_sections())
    tools = den.get_status()['tools']
    for t, heater, fan in ((0, 'extruder', 'hotend_fan'),
                           (1, 'extruder1', 'hotend_fan1'),
                           (2, 'extruder2', 'hotend_fan2')):
        assert tools['T%d' % t]['heater'] == heater
        assert tools['T%d' % t]['fan'] == fan
        assert tools['T%d' % t]['extruder'] == 'extruder'


def test_multi_hotend_defaults_without_tool_sections(tmp_path):
    """[extruderN] and [heater_fan hotend_fanN] are picked up by name."""
    _, den = make_shared(tmp_path, setup=multi_hotend())
    assert [den.tools[t].heater for t in range(3)] == [
        'extruder', 'extruder1', 'extruder2']
    assert [den.tools[t].fan for t in range(3)] == [
        'hotend_fan', 'hotend_fan1', 'hotend_fan2']


def test_multi_hotend_motion_stays_on_shared_extruder(tmp_path):
    printer, den = make_shared(tmp_path, setup=multi_hotend(),
                               tools=tool_sections())
    g = printer.gcode
    g.scripts.clear()
    for tool in (1, 2, 0, 1):
        g.run("T%d" % (tool,))
        assert printer.toolhead.active_extruder == 'extruder'
    text = " ".join(g.scripts)
    assert "ACTIVATE_EXTRUDER" not in text
    assert "EXTRUDER=extruder1" not in text and "EXTRUDER=extruder2" not in text
    assert all("EXTRUDER=extruder " in s for s in g.scripts
               if s.startswith("SET_PRESSURE_ADVANCE"))
    # lock / unlock are E moves on the toolhead's (shared) extruder
    assert set(e_steps(printer.toolhead)) <= {-3., .5}


def test_multi_hotend_extrude_check_uses_active_hotend(tmp_path):
    printer, den = make_shared(tmp_path, setup=multi_hotend(),
                               tools=tool_sections())
    th, heaters = printer.toolhead, printer.heaters
    t0 = heaters.lookup_heater('extruder')
    t1 = heaters.lookup_heater('extruder1')
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=1")
    # T0's heater cold, T1's hot: T1 may extrude on the shared extruder
    t0.can_extrude, t1.can_extrude = False, True
    th.manual_move([None, None, None, 5.], 5.)
    assert th.e == 5.
    assert printer.extruder.heater is t0        # restored after the check
    # T1 cold: blocked although T0 is hot
    t0.can_extrude, t1.can_extrude = True, False
    with pytest.raises(CommandError, match="Extrude below minimum temp"):
        th.manual_move([None, None, None, 6.], 5.)
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=0")
    th.manual_move([None, None, None, 6.], 5.)
    assert th.e == 6.


def test_multi_hotend_lock_moves_check_moving_hotend(tmp_path):
    printer, den = make_shared(tmp_path, setup=multi_hotend(),
                               tools=tool_sections())
    heaters = printer.heaters
    # T0 (docking) hot, T1 (picked up) cold: T0's unlock / lock are E
    # moves, T1's unlock / lock fall back to FORCE_MOVE on the shared
    # extruder
    heaters.lookup_heater('extruder1').can_extrude = False
    printer.gcode.run("T1")
    assert printer.force_moves == [('extruder', -3.), ('extruder', .5)]
    assert e_steps(printer.toolhead) == [-3., .5]


def test_multi_hotend_temp_commands(tmp_path):
    printer, den = make_shared(tmp_path, setup=multi_hotend(),
                               tools=tool_sections())
    g, heaters = printer.gcode, printer.heaters
    g.run("DD_SET_ACTIVE_TOOL TOOL=2")
    heaters.calls.clear()
    g.run("M104 S210")          # slicer: active hotend
    g.run("M109 S215")
    g.run("M104 T1 S180")       # explicit tool
    g.run("M104 T0 S170")
    assert heaters.calls == [('extruder2', 210., False),
                             ('extruder2', 215., True),
                             ('extruder1', 180., False),
                             ('extruder', 170., False)]


def test_multi_hotend_heater_handoff(tmp_path):
    printer, den = make_shared(tmp_path, setup=multi_hotend(),
                               tools=tool_sections())
    heaters = printer.heaters
    heaters.lookup_heater('extruder').target = 245.
    heaters.calls.clear()
    printer.gcode.run("T2")
    assert heaters.calls[:2] == [('extruder2', 245., False),
                                 ('extruder', 0., False)]
    assert printer.temp_waits == [('extruder2', 243.)]


def test_multi_hotend_status_has_temps_and_fans(tmp_path):
    printer, den = make_shared(tmp_path, setup=multi_hotend(),
                               tools=tool_sections())
    printer.heaters.lookup_heater('extruder1').target = 200.
    printer.objects['heater_fan hotend_fan1'].speed = 1.
    t1 = den.get_status()['tools']['T1']
    assert t1['target'] == 200. and t1['temperature'] == 200.
    assert t1['fan_speed'] == 1.
    assert den.get_status()['tools']['T0']['fan_speed'] == 0.


def test_hotend_heater_with_stepper_rejected(tmp_path):
    """[extruder1] must be heater-only: its stepper would duplicate the
    shared extruder's pins."""
    def setup(printer):
        printer.add_extruder('extruder1', stepper=True)
    with pytest.raises(ConfigError, match=r"\[extruder1\] has its own stepper"):
        make_shared(tmp_path, setup=setup)


def test_tool_extruder_must_be_shared(tmp_path):
    with pytest.raises(ConfigError, match="all hotends share"):
        make_shared(tmp_path, setup=multi_hotend(),
                    tools={1: {'extruder': 'extruder1'}})


def test_tool_number_must_match_section(tmp_path):
    with pytest.raises(ConfigError, match="tool_number"):
        make_shared(tmp_path, setup=multi_hotend(),
                    tools={1: {'tool_number': 2}})


def test_fan_must_watch_tool_heater(tmp_path):
    with pytest.raises(ConfigError, match="watches extruder1"):
        make_shared(tmp_path, setup=multi_hotend(),
                    tools={2: {'fan': 'hotend_fan1'}})
    with pytest.raises(ConfigError, match="heater_fan 'nope' not found"):
        make_shared(tmp_path, setup=multi_hotend(), tools={1: {'fan': 'nope'}})


def test_set_tool_params_heater_and_fan(tmp_path):
    printer, den = make_shared(tmp_path, setup=multi_hotend(fans=False))
    printer.add_heater_fan('fan_a', ('extruder1', 'extruder2'))
    g = printer.gcode
    g.run("DD_SET_TOOL_PARAMS TOOL=2 HEATER=extruder1 FAN=fan_a")
    assert (den.tools[2].heater, den.tools[2].fan) == ('extruder1', 'fan_a')
    section = nest_path(tmp_path).read_text().split(
        "[dd_tool T2]", 1)[1]
    assert "heater: extruder1" in section and "fan: fan_a" in section
    with pytest.raises(CommandError, match="watches"):
        g.run("DD_SET_TOOL_PARAMS TOOL=2 HEATER=extruder")
    g.run("DD_SET_TOOL_PARAMS TOOL=2 FAN=none")
    assert den.tools[2].fan is None


######################################################################
# dragons-den/dragonsnest.cfg: complete, self-contained hotend sections
######################################################################

def from_template(tmp_path):
    shutil.copy(TEMPLATE, str(nest_path(tmp_path)))
    return restart_from_file(tmp_path)


def test_template_has_complete_hotend_sections():
    cfg = read_cfg(TEMPLATE)
    heater_keys = {'nozzle_diameter', 'filament_diameter', 'heater_pin',
                   'sensor_type', 'sensor_pin', 'min_temp', 'max_temp',
                   'max_power', 'min_extrude_temp', 'control', 'pid_kp',
                   'pid_ki', 'pid_kd'}
    stepper = {'step_pin', 'dir_pin', 'enable_pin'}
    assert heater_keys | stepper <= set(cfg['extruder'])
    assert heater_keys <= set(cfg['extruder1'])
    assert not stepper & set(cfg['extruder1'])     # heater-only
    for fan, heater in (('hotend_fan', 'extruder'),
                        ('hotend_fan1', 'extruder1')):
        sec = cfg['heater_fan ' + fan]
        assert {'pin', 'max_power', 'heater', 'heater_temp'} <= set(sec)
        assert sec['heater'] == heater
    for t, heater, fan in ((0, 'extruder', 'hotend_fan'),
                           (1, 'extruder1', 'hotend_fan1')):
        sec = cfg['dd_tool T%d' % t]
        assert sec == dict(sec, tool_number=str(t), extruder='extruder',
                           heater=heater, fan=fan)
    assert int(cfg['dragons_den']['tool_count']) == 2


def test_template_boots(tmp_path):
    printer, den = from_template(tmp_path)
    assert den.nest.path == str(nest_path(tmp_path))
    assert [den.tools[t].heater for t in (0, 1)] == ['extruder', 'extruder1']
    assert [den.tools[t].fan for t in (0, 1)] == ['hotend_fan', 'hotend_fan1']
    assert den.config_conflicts == []


def test_docks_and_offsets_saved_in_tool_sections(tmp_path):
    printer, den = from_template(tmp_path)
    nest = nest_path(tmp_path)
    den.state.docks = {0: [50., 10., None], 1: [120.25, 10.5, 42.]}
    printer.gcode.run("DD_SET_OFFSET TOOL=1 X=0.125 Y=-0.25 Z=0.05")
    cfg = read_cfg(nest)
    t0, t1 = cfg['dd_tool T0'], cfg['dd_tool T1']
    assert (t0['dock_x'], t0['dock_y']) == ('50', '10')
    assert 'dock_z' not in t0
    assert (t0['offset_x'], t0['offset_y'], t0['offset_z']) == ('0', '0', '0')
    assert (t1['dock_x'], t1['dock_y'], t1['dock_z']) == ('120.25', '10.5',
                                                          '42')
    assert (t1['offset_x'], t1['offset_y'], t1['offset_z']) == (
        '0.125', '-0.25', '0.05')
    text = nest.read_text()
    # Written in place: comments and other sections kept, no duplicates
    assert "#   Switch triggered while T0 sits in its dock" in text
    assert text.count("\n[dd_tool T1]\n") == 1
    assert text.count("dock_x:") == 2
    state_block = text.split(dragons_den.STATE_MARKER, 1)[1]
    assert "[tool" not in state_block and "active_tool" in state_block
    # Restart: read back from the sections
    printer2, den2 = restart_from_file(tmp_path)
    assert den2.state.docks[1] == [120.25, 10.5, 42.]
    assert den2.state.offset(1) == approx3([0.125, -0.25, 0.05])
    # Klipper reads every option of the section
    assert den2.tool_sections[1].dock_sensor_pin is None


def test_legacy_state_block_migrates_to_tool_sections(tmp_path):
    nest = nest_path(tmp_path)
    nest.write_text(
        "[dragons_den]\ntool_count: 2\n\n%s\n#~# [state]\n"
        "#~# active_tool = 1\n#~#\n#~# [tool T1]\n#~# dock_x = 120.000000\n"
        "#~# dock_y = 10.000000\n#~# offset_x = 0.500000\n"
        "#~# offset_y = 0.000000\n#~# offset_z = -0.100000\n"
        % dragons_den.STATE_MARKER)
    printer, den = make(tmp_path)
    assert den.state.docks[1] == [120., 10., None]
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=1")      # any save
    cfg = read_cfg(nest)
    assert cfg['dd_tool T1']['tool_number'] == '1'
    assert cfg['dd_tool T1']['dock_x'] == '120'
    assert cfg['dd_tool T1']['offset_z'] == '-0.1'
    assert "[tool T1]" not in nest.read_text()
    assert reload_state(tmp_path).offset(1) == approx3([0.5, 0., -0.1])


def test_legacy_dragons_den_tool_section_still_used(tmp_path):
    nest = nest_path(tmp_path)
    nest.write_text("[dragons_den]\ntool_count: 2\n\n[dragons_den T1]\n"
                    "pressure_advance: 0.05\n")
    printer = FakePrinter(str(tmp_path / "printer.cfg"))
    printer.add_object("dragons_den T1", dragons_den.load_config_prefix(
        FakeConfig(printer, {'pressure_advance': 0.05},
                   name="dragons_den T1")))
    den = dragons_den.load_config(FakeConfig(printer, BASE_OPTIONS))
    printer.send_event("klippy:connect")
    printer.send_event("klippy:ready")
    den.state.docks[1] = [120., 10., None]
    den._save()
    text = nest.read_text()
    assert "[dd_tool T1]" not in text
    assert read_cfg(nest)['dragons_den T1']['dock_x'] == '120'


def test_both_tool_section_names_rejected(tmp_path):
    printer = FakePrinter(str(tmp_path / "printer.cfg"))
    for name in ("dd_tool T1", "dragons_den T1"):
        printer.add_object(name, dragons_den.load_config_prefix(
            FakeConfig(printer, {}, name=name)))
    with pytest.raises(ConfigError, match="defined twice"):
        dragons_den.load_config(FakeConfig(printer, BASE_OPTIONS))


def test_set_hotend_writes_heater_fan_and_tool_sections(tmp_path):
    printer, den = from_template(tmp_path)
    nest = nest_path(tmp_path)
    printer.gcode.run(
        'DD_SET_HOTEND TOOL=1 HEATER_PIN=EBBCan:PB10'
        ' SENSOR_TYPE="Generic 3950" SENSOR_PIN=EBBCan:PA5'
        ' PID_KP=24.5 PID_KI=1.5 PID_KD=99 MAX_POWER=0.8'
        ' FAN_PIN=EBBCan:PA2 FAN_HEATER_TEMP=45 FAN_MAX_POWER=0.9'
        ' DOCK_SENSOR_PIN=^PG13 PRESSURE_ADVANCE=0.045'
        ' PRESSURE_ADVANCE_SMOOTH_TIME=0.03')
    cfg = read_cfg(nest)
    e1, f1, t1 = (cfg['extruder1'], cfg['heater_fan hotend_fan1'],
                  cfg['dd_tool T1'])
    assert (e1['heater_pin'], e1['sensor_type'], e1['sensor_pin']) == (
        'EBBCan:PB10', 'Generic 3950', 'EBBCan:PA5')
    assert (e1['pid_kp'], e1['pid_ki'], e1['pid_kd']) == ('24.5', '1.5', '99')
    assert e1['max_power'] == '0.8'
    assert (f1['pin'], f1['heater_temp'], f1['max_power']) == (
        'EBBCan:PA2', '45', '0.9')
    assert f1['heater'] == 'extruder1'
    assert t1['dock_sensor_pin'] == '^PG13'
    assert t1['pressure_advance'] == '0.045'
    assert t1['pressure_advance_smooth_time'] == '0.03'
    text = nest.read_text()
    assert text.count("pid_Kp:") == 2         # replaced, not appended
    assert "pid_Kp: 24.5" in text             # Klipper's spelling kept
    assert "[extruder]\n# Shared stepper" in text
    assert den.restart_pending
    # Hardware is not live; the tuning is when T1 is on the toolhead
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=1")
    assert printer.extruder.pressure_advance == 0.045
    # The panel sees what the file holds
    hw = den.get_status()['tools']['T1']['hardware']
    assert hw['heater_section'] == 'extruder1'
    assert hw['heater']['sensor_type'] == 'Generic 3950'
    assert hw['fan']['heater_temp'] == '45'
    # And Klipper gets it after a restart
    printer2, den2 = restart_from_file(tmp_path)
    assert den2.dock_sensor_pins == {1: '^PG13'}
    assert den2.tools[1].smooth_time == 0.03


def test_set_hotend_creates_a_new_hotend(tmp_path):
    printer, den = from_template(tmp_path)
    nest = nest_path(tmp_path)
    printer.gcode.run("DD_SET_CONFIG TOOL_COUNT=3")
    printer2, den2 = restart_from_file(tmp_path)
    printer2.gcode.run(
        'DD_SET_HOTEND TOOL=2 HEATER=extruder2 HEATER_PIN=EBBCan:PB11'
        ' SENSOR_TYPE="Generic 3950" SENSOR_PIN=EBBCan:PA6'
        ' FAN_PIN=EBBCan:PA7')
    cfg = read_cfg(nest)
    e2 = cfg['extruder2']
    assert not {'step_pin', 'dir_pin', 'enable_pin'} & set(e2)
    assert {'nozzle_diameter', 'filament_diameter', 'control', 'pid_kp',
            'max_temp', 'min_temp'} <= set(e2)
    assert cfg['heater_fan hotend_fan2']['heater'] == 'extruder2'
    assert cfg['dd_tool T2'] == dict(cfg['dd_tool T2'], tool_number='2',
                                     heater='extruder2', fan='hotend_fan2')
    printer3, den3 = restart_from_file(tmp_path)
    assert den3.tools[2].heater == 'extruder2'
    assert den3.tools[2].fan == 'hotend_fan2'


@pytest.mark.parametrize("params, match", [
    ('HEATER_PIN="bad pin"', "invalid heater_pin"),
    ("MAX_POWER=1.5", "max_power must be <= 1"),
    ("CONTROL=bangbang", "invalid control"),
    ("FAN_PIN=PA1:x:y", "invalid pin"),
    ("HEATER=extruder2 HEATER_PIN=PB1", "needs SENSOR_TYPE, SENSOR_PIN"),
    ("", "no hotend settings"),
])
def test_set_hotend_rejects_bad_values(tmp_path, params, match):
    printer, den = from_template(tmp_path)
    before = nest_path(tmp_path).read_text()
    with pytest.raises(CommandError, match=match):
        printer.gcode.run("DD_SET_HOTEND TOOL=1 " + params)
    assert nest_path(tmp_path).read_text() == before


def test_pid_calibrate_saves_to_hotend_section(tmp_path):
    printer, den = from_template(tmp_path)
    printer.gcode.run("DD_PID_CALIBRATE TOOL=1 TARGET=240")
    assert printer.pid_runs == [('extruder1', 240.)]
    e1 = read_cfg(nest_path(tmp_path))['extruder1']
    assert (e1['control'], e1['pid_kp'], e1['pid_ki'], e1['pid_kd']) == (
        'pid', '21.500', '1.250', '92.400')
    # Not left for SAVE_CONFIG, which would override dragonsnest.cfg
    assert printer.configfile.removed == ['extruder1']
    assert 'extruder1' not in printer.configfile.pending
    assert den.restart_pending
    # T0 tunes [extruder]
    printer.gcode.run("DD_PID_CALIBRATE TOOL=0 TARGET=250")
    assert read_cfg(nest_path(tmp_path))['extruder']['pid_kp'] == '21.500'


def test_config_conflicts_reported(tmp_path):
    shutil.copy(TEMPLATE, str(nest_path(tmp_path)))
    cfg = read_cfg(nest_path(tmp_path))

    def setup(printer):
        running = dict(cfg)
        running['extruder1'] = dict(cfg['extruder1'], pid_kp='30.0')
        printer.configfile.config = running
    printer, den = restart_from_file(tmp_path, setup=setup)
    # restart_from_file sets the running config to the file: redo with
    # the overriding printer.cfg value
    printer.configfile.config = dict(
        cfg, extruder1=dict(cfg['extruder1'], pid_kp='30.0'))
    den._handle_ready()
    st = den.get_status()['config_conflicts']
    assert len(st) == 1 and "[extruder1] pid_kp" in st[0] and "30.0" in st[0]


def test_dd_tool_module_loads_tool_sections(tmp_path):
    """Klipper loads [dd_tool T1] from klippy/extras/dd_tool.py"""
    import dd_tool
    printer = FakePrinter(str(tmp_path / "printer.cfg"))
    params = dd_tool.load_config_prefix(FakeConfig(
        printer, {'tool_number': 1, 'heater': 'extruder1',
                  'dock_x': 120, 'dock_y': 10, 'offset_z': 0.05},
        name="dd_tool T1"))
    assert (params.tool, params.heater, params.section) == (
        1, 'extruder1', 'dd_tool T1')


######################################################################
# FIRMWARE_RESTART once after a plugin update
######################################################################

def start(tmp_path, monkeypatch, version, **options):
    monkeypatch.setattr(dragons_den, 'code_version', lambda: version)
    return make(tmp_path, **options)


def test_first_start_records_version_without_restart(tmp_path, monkeypatch):
    printer, den = start(tmp_path, monkeypatch, "aaa111")
    assert printer.firmware_restarts == 0
    stamp = tmp_path / "dragons-den" / ".dd_plugin_version"
    assert stamp.read_text().strip() == "aaa111"


def test_update_restarts_firmware_once(tmp_path, monkeypatch):
    start(tmp_path, monkeypatch, "aaa111")
    # Moonraker updates the repo and restarts klipper (managed_services)
    printer, den = start(tmp_path, monkeypatch, "bbb222")
    assert printer.firmware_restarts == 1
    assert den.updated_from == "aaa111"
    assert any("FIRMWARE_RESTART" in m for m in printer.gcode.info)
    # The FIRMWARE_RESTART starts Klipper again: no second restart
    printer, den = start(tmp_path, monkeypatch, "bbb222")
    assert printer.firmware_restarts == 0


def test_update_restart_can_be_disabled(tmp_path, monkeypatch):
    start(tmp_path, monkeypatch, "aaa111")
    printer, den = start(tmp_path, monkeypatch, "bbb222",
                         firmware_restart_on_update='False')
    assert printer.firmware_restarts == 0
    stamp = tmp_path / "dragons-den" / ".dd_plugin_version"
    assert stamp.read_text().strip() == "bbb222"


def test_update_restart_never_loops_when_stamp_unwritable(tmp_path,
                                                         monkeypatch):
    start(tmp_path, monkeypatch, "aaa111")
    stamp = tmp_path / "dragons-den" / ".dd_plugin_version"
    stamp.unlink()
    stamp.mkdir()           # cannot be written as a file
    printer, den = start(tmp_path, monkeypatch, "bbb222")
    assert printer.firmware_restarts == 0


def test_code_version_reads_git_head(tmp_path):
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "refs" / "heads" / "main").write_text("abc123\n")
    assert dragons_den._git_head(str(tmp_path)) == "abc123"
    (git / "refs" / "heads" / "main").unlink()
    (git / "packed-refs").write_text("# pack\ndef456 refs/heads/main\n")
    assert dragons_den._git_head(str(tmp_path)) == "def456"
    assert dragons_den._git_head(str(tmp_path / "nope")) is None
    # This checkout: a commit id or a file hash
    assert dragons_den.code_version()


######################################################################
# Sensor query, per-sensor switches, hotend colors
######################################################################

def sensor_rows(den):
    return {s['id']: s for s in den.get_status()['sensor_list']}


def test_sensor_list_lists_every_slot(tmp_path):
    printer, den, buttons = make_sensored(tmp_path, docks=(0, 2))
    seat(buttons, toolhead=True, docks={0: True, 2: False})
    rows = sensor_rows(den)
    assert [r for r in rows] == ['toolhead', 'dock_t0', 'dock_t1', 'dock_t2']
    assert rows['toolhead']['detected'] is True
    assert rows['toolhead']['pin'] == TH_PIN
    assert rows['dock_t0']['detected'] is True
    assert rows['dock_t2']['detected'] is False
    assert rows['dock_t1']['configured'] is False
    assert rows['dock_t1']['detected'] is None
    assert rows['dock_t1']['setting'] == 'dock_sensor_t1_enabled'


def test_query_sensors_reports_states(tmp_path):
    printer, den, buttons = make_sensored(tmp_path, docks=(0, 1))
    seat(buttons, toolhead=False, docks={0: True, 1: False})
    printer.gcode.run("DD_QUERY_SENSORS")
    out = printer.gcode.info[-1]
    assert "Toolhead Sensor (%s): Not Detected" % (TH_PIN,) in out
    assert "Dock T0 (%s): Detected" % (DOCK_PINS[0],) in out
    assert "Dock T1 (%s): Not Detected" % (DOCK_PINS[1],) in out
    assert "Dock T2: not configured" in out


def test_query_sensors_without_sensors(tmp_path):
    printer, den = make(tmp_path)
    printer.gcode.run("DD_QUERY_SENSORS")
    out = printer.gcode.info[-1]
    assert "Toolhead Sensor: not configured" in out
    assert "Dock T0: not configured" in out and "Dock T1: not configured" in out


def test_query_sensors_includes_filament_and_probe(tmp_path):
    class Obj:
        def __init__(self, status):
            self.status = status

        def get_status(self, eventtime):
            return self.status
    printer = FakePrinter(str(tmp_path / "printer.cfg"))
    printer.add_object('filament_switch_sensor runout',
                       Obj({'filament_detected': True, 'enabled': True}))
    printer.add_object('probe', Obj({'last_query': False}))
    den = dragons_den.load_config(FakeConfig(printer, BASE_OPTIONS))
    printer.send_event("klippy:connect")
    printer.send_event("klippy:ready")
    rows = sensor_rows(den)
    assert rows['filament_switch_sensor runout']['detected'] is True
    assert rows['filament_switch_sensor runout']['sensor'] == 'runout'
    assert rows['probe']['detected'] is False
    printer.gcode.run("DD_QUERY_SENSORS")
    assert "Filament runout: Detected" in printer.gcode.info[-1]
    assert "Probe: Not Detected (last QUERY_PROBE)" in printer.gcode.info[-1]


def test_sensor_switches_saved_and_applied(tmp_path):
    printer, den, buttons = make_sensored(tmp_path, docks=(0, 1))
    printer.gcode.run("DD_SET_CONFIG TOOLHEAD_SENSOR_ENABLED=False"
                      " DOCK_SENSOR_T1_ENABLED=False")
    cfg = read_cfg(nest_path(tmp_path))
    assert cfg['dragons_den']['toolhead_sensor_enabled'] == 'False'
    assert cfg['dd_tool T1']['dock_sensor_enabled'] == 'False'
    assert cfg['dd_tool T1']['tool_number'] == '1'
    assert den.restart_pending
    assert den.get_status()['pending_settings'][
        'dock_sensor_t1_enabled'] is False
    printer.gcode.run("DD_QUERY_SENSORS")
    assert "applies after RESTART" in printer.gcode.info[-1]
    # Restart from the file; the pins stay set in [dragons_den]
    cfg_opts = dict(cfg['dragons_den'], toolhead_sensor_pin=TH_PIN,
                    dock_sensor_pin_t0=DOCK_PINS[0],
                    dock_sensor_pin_t1=DOCK_PINS[1], tool_count=3)
    printer2 = FakePrinter(str(tmp_path / "printer.cfg"))
    printer2.add_object('dd_tool T1', dragons_den.load_config_prefix(
        FakeConfig(printer2, cfg['dd_tool T1'], name='dd_tool T1')))
    den2 = dragons_den.load_config(FakeConfig(printer2, dict(
        BASE_OPTIONS, **cfg_opts)))
    printer2.send_event("klippy:connect")
    printer2.send_event("klippy:ready")
    rows = sensor_rows(den2)
    assert rows['toolhead']['configured'] and not rows['toolhead']['enabled']
    assert rows['dock_t1']['configured'] and not rows['dock_t1']['enabled']
    assert rows['dock_t0']['enabled']
    callbacks = printer2.lookup_object('buttons').callbacks
    assert TH_PIN not in callbacks and DOCK_PINS[1] not in callbacks
    assert DOCK_PINS[0] in callbacks
    assert den2.toolhead_present is None
    assert den2.get_status()['settings']['dock_sensor_t1_enabled'] is False
    # and back on
    printer2.gcode.run("DD_SET_CONFIG DOCK_SENSOR_T1_ENABLED=True")
    assert read_cfg(nest_path(tmp_path))['dd_tool T1'][
        'dock_sensor_enabled'] == 'True'


def test_dock_switch_in_dragons_den_section(tmp_path):
    """dock_sensor_t<n>_enabled in [dragons_den] is read too"""
    printer, den, buttons = make_sensored(
        tmp_path, docks=(0, 1), dock_sensor_t0_enabled='False')
    rows = sensor_rows(den)
    assert not rows['dock_t0']['enabled'] and rows['dock_t1']['enabled']
    assert DOCK_PINS[0] not in buttons.callbacks


def test_sensor_switch_beyond_tool_count(tmp_path):
    printer, den = make(tmp_path)
    with pytest.raises(CommandError):
        printer.gcode.run("DD_SET_CONFIG DOCK_SENSOR_T5_ENABLED=False")


@pytest.mark.parametrize('raw, want', [
    ('FF0000', 'FF0000'), ('ff0000', 'FF0000'), ('#ff0000', 'FF0000'),
    ('"#00ff00"', '00FF00'), ('abc', 'AABBCC'), ('purple', '8E24AA'),
    ('none', None)])
def test_parse_color(raw, want):
    assert dragons_den._parse_color(raw) == want


@pytest.mark.parametrize('raw', ['', 'ff00', 'zzzzzz', '#12345g'])
def test_parse_color_rejects(raw):
    with pytest.raises(ValueError):
        dragons_den._parse_color(raw)


def test_tool_color_saved_and_loaded(tmp_path):
    printer, den = make_shared(tmp_path, setup=multi_hotend(),
                               tools=tool_sections())
    printer.gcode.run("DD_SET_HOTEND TOOL=1 COLOR=e53935")
    printer.gcode.run("DD_SET_HOTEND TOOL=2 COLOR=blue")
    assert den.get_status()['tools']['T1']['color'] == 'E53935'
    text = nest_path(tmp_path).read_text()
    # no '#': Klipper would read " #..." as a comment
    assert 'color: E53935' in text and 'color: 1E88E5' in text
    assert '#e53935' not in text.lower()
    cfg = read_cfg(nest_path(tmp_path))
    assert cfg['dd_tool T1']['color'] == 'E53935'
    assert not den.restart_pending          # colors apply at once
    printer.gcode.run("DD_SET_CONFIG TOOL_COUNT=3")   # for the restart
    printer2, den2 = restart_from_file(tmp_path)
    assert den2.get_status()['tools']['T1']['color'] == 'E53935'
    assert den2.get_status()['tools']['T2']['color'] == '1E88E5'
    assert den2.get_status()['tools']['T0']['color'] is None
    printer2.gcode.run("DD_SET_HOTEND TOOL=1 COLOR=none")
    assert den2.tools[1].color is None
    assert 'color: E53935' not in nest_path(tmp_path).read_text()


def test_tool_color_with_hash_is_rejected(tmp_path):
    """G-code drops everything from "#": say so instead of clearing it"""
    printer, den = make_shared(tmp_path, setup=multi_hotend(),
                               tools=tool_sections())
    printer.gcode.run("DD_SET_HOTEND TOOL=1 COLOR=red")
    with pytest.raises(CommandError, match="without '#'"):
        printer.gcode.run("DD_SET_HOTEND TOOL=1 COLOR=#00ff00")
    assert den.tools[1].color == 'E53935'


def test_invalid_color_in_config(tmp_path):
    printer = FakePrinter(str(tmp_path / "printer.cfg"))
    with pytest.raises(ConfigError, match="invalid color"):
        dragons_den.load_config_prefix(FakeConfig(
            printer, {'color': 'pink-ish'}, name='dd_tool T1'))


def test_mainsail_tool_macros(tmp_path):
    """gcode_macro T<n> objects carry color (bare hex) and active, which
    Mainsail's dashboard tool buttons read."""
    printer, den = make_shared(tmp_path, setup=multi_hotend(),
                               tools=tool_sections())
    printer.gcode.run("DD_SET_HOTEND TOOL=1 COLOR=8e24aa")
    m1 = printer.lookup_object('gcode_macro T1')
    assert m1.get_status() == {'color': '8E24AA', 'active': False}
    assert printer.lookup_object('gcode_macro T0').get_status()['color'] == ''
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=1")
    assert m1.get_status()['active'] is True
    assert printer.lookup_object('gcode_macro T0').get_status()[
        'active'] is False


def test_mainsail_tool_macros_optional(tmp_path):
    printer, den = make(tmp_path, mainsail_tool_colors='False')
    assert printer.lookup_object('gcode_macro T0', None) is None
    printer, den = make(tmp_path / "b", register_t_commands='False')
    assert printer.lookup_object('gcode_macro T0', None) is None


def test_own_tool_macros_get_color_and_active(tmp_path):
    """With your own [gcode_macro T<n>] (register_t_commands: False), the
    variable_color / variable_active you defined are kept up to date."""
    import types
    macros = {}

    def setup(printer):
        for t in range(3):
            macros[t] = types.SimpleNamespace(
                variables={'color': '', 'active': False, 'other': 1})
            printer.add_object('gcode_macro T%d' % (t,), macros[t])
        multi_hotend()(printer)
    printer, den = make_shared(tmp_path, setup=setup, tools=tool_sections(),
                               register_t_commands='False')
    printer.gcode.run("DD_SET_HOTEND TOOL=2 COLOR=yellow")
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=2")
    assert macros[2].variables == {'color': 'FDD835', 'active': True,
                                   'other': 1}
    assert macros[0].variables['active'] is False


def test_old_quoted_hash_colors_still_load(tmp_path):
    """Files written by the previous version: color: "#e53935" """
    printer = FakePrinter(str(tmp_path / "printer.cfg"))
    params = dragons_den.load_config_prefix(FakeConfig(
        printer, {'color': '"#e53935"'}, name='dd_tool T1'))
    assert params.color == 'E53935'


def test_hash_color_line_is_a_comment_in_klipper(tmp_path):
    """Why colors are stored bare: Klipper's parser cuts " #..." off."""
    path = nest_path(tmp_path)
    path.write_text("[dd_tool T1]\ncolor: #E53935\n")
    assert read_cfg(path)['dd_tool T1']['color'] == ''


######################################################################
# dock_extra_y, DD_SET_DOCK, front_dock_max_y, dashboard layout
######################################################################

def test_tool_change_with_dock_extra_y(tmp_path):
    """Docking pushes on dock_extra_y past the entry point; undocking
    stops 5 mm short, unlocks, then goes fully in to dock_y -
    dock_extra_y."""
    printer, den = make(tmp_path, tool_count=3, dock_extra_y=2)
    setup_tools(printer, den)
    g, th = printer.gcode, printer.toolhead
    g.run("T1")
    assert [m[0] for m in th.moves] == [
        (100., 100., 25., 0.),                      # z hop
        (100., 80., 25., 0.),                       # 1. Y to safe_y
        (50., 80., 25., 0.),                        # 2. X to dock_x
        (50., 10., 25., 0.),                        # 2. -Y to dock entry
        (50., 8., 25., 0.),                         # 3. push in 2 mm
        (45., 8., 25., 0.),                         # 4. X -5 into the lock
        (45., 8., 25., -3.),                        # 5. unlock
        (45., 80., 25., -3.),                       # 6. back to safe_y
        (45., 80., 25., -2.5),                      # 7. lock
        (45., 80., 25., -2.5),                      # 1. Y to safe_y
        (115., 80., 25., -2.5),                     # 2. X to the slot
        (115., 15., 25., -2.5),                     # 2. stop at dock_y + 5
        (115., 15., 25., -5.5),                     # 3. unlock
        (115., 8., 25., -5.5),                      # 4. fully in: 10 - 2
        (120., 8., 25., -5.5),                      # 5. X +5
        (120., 80., 25., -5.5),                     # 6. back to safe_y
        (120., 80., 25., -5.),                      # 7. lock
        (101., 99.5, 25., -5.),                     # 8. saved XY + offset
        (101., 99.5, 20.2, -5.),                    # 8. saved Z + offset
    ]
    assert_blocking(th)


def test_slow_test_dock_with_dock_extra_y(tmp_path):
    printer, den = make(tmp_path, tool_count=3, dock_extra_y=1.5)
    setup_tools(printer, den)
    th = printer.toolhead
    printer.gcode.run("DD_TEST_DOCK")
    ys = [m[0][1] for m in th.moves]
    assert ys[ys.index(10.):ys.index(10.) + 2] == [10., 8.5]
    seated = [m for m in th.moves if m[0][1] == 8.5]
    assert [m[0][0] for m in seated] == [50., 45., 45.]   # seat, slide, unlock
    # seat and slide at verify_speed (the unlock is an extruder move)
    assert all(m[1] == pytest.approx(den.verify_speed) for m in seated[:2])
    assert th.moves[-3][0][1] == 80.                      # back to safe_y
    assert th.moves[-2][0][3] - th.moves[-3][0][3] == .5  # lock
    assert th.moves[-1][0][:2] == (150., 150.)            # bed center
    assert_blocking(th)
    assert den.state.active_tool == -1


def test_dock_extra_y_beyond_y_min(tmp_path):
    printer, den = make(tmp_path, tool_count=3, dock_extra_y=12)
    setup_tools(printer, den)                # docks at Y=10, Y min is 0
    with pytest.raises(CommandError, match="beyond the Y minimum"):
        printer.gcode.run("T1")
    assert den.state.active_tool == 0


def test_dock_extra_y_in_verify_prompt_and_settings(tmp_path):
    printer, den = make(tmp_path, dock_extra_y=2)
    g, th = printer.gcode, printer.toolhead
    g.run("DD_CALIBRATE_DOCKS")
    text = " ".join(g.prompts())
    assert "flush with the T0 dock entry holes" in text
    assert "dock_extra_y (2mm)" in text
    th.hand_move(x=50., y=10.)
    g.run("DD_RESPOND ACTION=accept")
    assert "pushes on 2mm -Y" in " ".join(g.prompts())
    assert den.get_status()['settings']['dock_extra_y'] == 2.
    g.run("DD_SET_CONFIG DOCK_EXTRA_Y=3.5")
    assert read_cfg(nest_path(tmp_path))['dragons_den'][
        'dock_extra_y'] == '3.5'
    with pytest.raises(CommandError, match="dock_extra_y must be >= 0"):
        g.run("DD_SET_CONFIG DOCK_EXTRA_Y=-1")


def test_set_dock_by_hand(tmp_path):
    printer, den = make(tmp_path, tool_count=3, front_dock_max_y=40)
    g = printer.gcode
    g.run("DD_SET_DOCK TOOL=1 X=120.5 Y=40")      # limit is inclusive
    assert den.state.docks[1] == [120.5, 40., None]
    assert read_cfg(nest_path(tmp_path))['dd_tool T1']['dock_y'] == '40'
    g.run("DD_SET_DOCK TOOL=1 Y=12")              # X kept
    assert den.state.docks[1][:2] == [120.5, 12.]
    with pytest.raises(CommandError, match="must be <= 40.000"):
        g.run("DD_SET_DOCK TOOL=1 Y=40.01")
    assert den.state.docks[1][1] == 12.
    with pytest.raises(CommandError, match="give X= and Y="):
        g.run("DD_SET_DOCK TOOL=2 X=10")


@pytest.mark.parametrize('limit, dock_y, ok', [
    (60., 60., True), (60., 60.5, False), (80., 70., True), (30., 35., False)])
def test_front_dock_max_y_boundary(tmp_path, limit, dock_y, ok):
    """Raising front_dock_max_y allows deeper docks, lowering it tightens
    the front zone; a dock beyond it is refused before any motion."""
    printer, den = make(tmp_path, tool_count=3, front_dock_max_y=limit)
    setup_tools(printer, den)
    den.state.docks[1] = [120., dock_y, None]
    if ok:
        printer.gcode.run("T1")
        assert den.state.active_tool == 1
    else:
        with pytest.raises(CommandError, match="not on the front dock bar"):
            printer.gcode.run("T1")
        assert printer.toolhead.moves == []
        assert den.state.active_tool == 0


def test_front_dock_default_is_middle_of_y(tmp_path):
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    y_max = den._toolhead_status()['axis_maximum'][1]
    den.state.docks[1] = [120., y_max / 2., None]   # middle: rejected
    with pytest.raises(CommandError, match="must be <"):
        printer.gcode.run("T1")


def test_save_layout(tmp_path):
    printer, den = make(tmp_path)
    g = printer.gcode
    layout = "indicator:1:0,sensors:1:0,tools:1:3,hotends:3:0"
    g.run("DD_SAVE_LAYOUT LAYOUT=" + layout)
    assert den.get_status()['panel_layout'] == layout
    assert read_cfg(nest_path(tmp_path))['dragons_den'][
        'panel_layout'] == layout
    assert not den.restart_pending
    _, den2 = restart_from_file(tmp_path)
    assert den2.get_status()['panel_layout'] == layout
    with pytest.raises(CommandError, match="invalid LAYOUT"):
        g.run("DD_SAVE_LAYOUT LAYOUT=bad")
    g.run("DD_SAVE_LAYOUT LAYOUT=none")
    assert den.get_status()['panel_layout'] == ''
    assert 'panel_layout' not in read_cfg(nest_path(tmp_path))[
        'dragons_den']



######################################################################
# Auto-homing with leveling, no_probe manual offsets
######################################################################

def unhomed_tools(tmp_path, setup=None, **options):
    printer = FakePrinter(str(tmp_path / "printer.cfg"))
    leveled = []
    for name, cmd in (('z_tilt', 'Z_TILT_ADJUST'),
                      ('quad_gantry_level', 'QUAD_GANTRY_LEVEL')):
        if name in (setup or ()):
            printer.add_object(name, object())
            printer.gcode.register_command(
                cmd, lambda gcmd, c=cmd: leveled.append(c))
    opts = dict(BASE_OPTIONS, tool_count=3)
    opts.update(options)
    den = dragons_den.load_config(FakeConfig(printer, opts))
    printer.send_event("klippy:connect")
    printer.send_event("klippy:ready")
    den.state.docks = {0: [50., 10., None], 1: [120., 10., None],
                       2: [190., 10., None]}
    den.state.offsets.update({1: [1., -0.5, 0.2]})
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=0")
    printer.gcode.scripts.clear()
    return printer, den, leveled


@pytest.mark.parametrize('present, option, expect', [
    ((), 'auto', []),
    (('z_tilt',), 'auto', ['Z_TILT_ADJUST']),
    (('quad_gantry_level',), 'auto', ['QUAD_GANTRY_LEVEL']),
    (('z_tilt',), 'none', []),
    (('quad_gantry_level',), 'quad_gantry_level', ['QUAD_GANTRY_LEVEL']),
])
def test_unhomed_tool_change_homes_and_levels(tmp_path, present, option,
                                              expect):
    printer, den, leveled = unhomed_tools(
        tmp_path, present, auto_home_leveling=option)
    g, th = printer.gcode, printer.toolhead
    assert th.homed == set()
    g.run("T1")                                  # no "home first" error
    assert leveled == expect
    seq = [x for x in g.scripts if x.startswith(("G28", "Z_TILT",
                                                 "QUAD_GANTRY"))]
    assert seq == ["G28"] + expect + (["G28 Z"] if expect else [])
    # homing (and leveling) come before any tool-change motion
    assert g.scripts.index("G28") < g.scripts.index(
        "SAVE_GCODE_STATE NAME=_dragons_den_toolchange")
    assert den.state.active_tool == 1
    assert den.get_status()['auto_home_leveling_active'] == (
        expect[0].lower() if expect else 'none').replace(
            'z_tilt_adjust', 'z_tilt')
    # already homed: no homing on the next change
    g.scripts.clear()
    g.run("T0")
    assert not [x for x in g.scripts if x.startswith("G28")]


def test_unhomed_test_dock_homes(tmp_path):
    printer, den, _ = unhomed_tools(tmp_path)
    printer.gcode.run("DD_TEST_DOCK")
    assert printer.gcode.scripts[:2] == ["DD_TEST_DOCK", "G28"]
    assert den.state.active_tool == -1


def test_leveling_option_needs_its_section(tmp_path):
    with pytest.raises(ConfigError, match="needs a \\[z_tilt\\]"):
        unhomed_tools(tmp_path, (), auto_home_leveling='z_tilt')
    with pytest.raises(ConfigError):
        make(tmp_path, auto_home_leveling='bed_tilt')


def test_auto_home_leveling_saved(tmp_path):
    printer, den = make(tmp_path)
    printer.gcode.run("DD_SET_CONFIG AUTO_HOME_LEVELING=quad_gantry_level"
                      " LOCK_ENGAGE_DIST=2.5")
    cfg = read_cfg(nest_path(tmp_path))['dragons_den']
    assert cfg['auto_home_leveling'] == 'quad_gantry_level'
    assert cfg['lock_engage_dist'] == '2.5'
    with pytest.raises(CommandError, match="one of auto, none"):
        printer.gcode.run("DD_SET_CONFIG AUTO_HOME_LEVELING=bed")


def test_lock_engage_dist_option(tmp_path):
    printer, den = make(tmp_path, tool_count=3, lock_engage_dist=1.25,
                        lock_retract_dist=4)
    setup_tools(printer, den)
    printer.gcode.run("T1")
    assert e_steps(printer.toolhead) == [-4., 1.25, -4., 1.25]


def test_offsets_explicit_for_every_tool(tmp_path):
    """Every [dd_tool Tn] gets offset_x/y/z (0 until calibrated), so they
    can be edited by hand; T0 is the 0, 0, 0 reference."""
    printer, den = make(tmp_path, tool_count=3)
    den._save()
    cfg = read_cfg(nest_path(tmp_path))
    for t in range(3):
        sec = cfg['dd_tool T%d' % (t,)]
        assert (sec['offset_x'], sec['offset_y'], sec['offset_z']) == (
            '0', '0', '0')
    st = den.get_status()['offsets']
    assert st['T2'] == {'x': 0., 'y': 0., 'z': 0.}


def test_no_probe_manual_offsets(tmp_path):
    printer, den = make(tmp_path, tool_count=3, probe_type='no_probe')
    g = printer.gcode
    g.run("DD_SET_OFFSET TOOL=1 X=0.4 Y=-0.25 Z=0.1")
    g.run("DD_SET_CONFIG TOOL_COUNT=3 PROBE_TYPE=no_probe")  # for the restart
    g.run("DD_CALIBRATE_OFFSETS")
    out = g.info[-1]
    assert "no_probe" in out and "Manual offsets" in out
    assert "T1 X=0.400 Y=-0.250 Z=0.100" in out
    assert den._wizard is None and g.prompts() == []
    # edited by hand in the file -> used after a restart
    path = nest_path(tmp_path)
    text = path.read_text().replace("offset_y: -0.25", "offset_y: -0.3")
    path.write_text(text)
    _, den2 = restart_from_file(tmp_path)
    assert den2.state.offset(1) == pytest.approx([0.4, -0.3, 0.1])
    assert den2.probe_type == 'no_probe'
    # no "not calibrated" warning for a 0 offset in no_probe mode
    setup_tools(printer, den)
    den.state.offsets[2] = [0., 0., 0.]
    g.run("T2")
    assert not [m for m in g.info if "offset is 0, 0, 0" in m]


def test_zero_offset_warning_with_a_probe(tmp_path):
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    den.state.offsets[2] = [0., 0., 0.]
    printer.gcode.run("T2")
    assert any("T2 offset is 0, 0, 0" in m for m in printer.gcode.info)


######################################################################
# safe_y: the Y gate before every drop-off and pick-up
######################################################################

def test_safe_y_gate_is_first_and_x_only_behind_it(tmp_path):
    printer, den = make(tmp_path, tool_count=3, safe_y=120)
    setup_tools(printer, den)
    th = printer.toolhead
    printer.gcode.run("T1")
    moves = [m[0] for m in th.moves]
    assert moves[0] == (100., 100., 25., 0.)            # z hop (lift only)
    # docking: Y to safe_y first, waited for, before any X or Z move
    assert moves[1] == (100., 120., 25., 0.)
    assert th.events[th.events.index(('move', moves[1])) + 1] == ('wait',)
    assert moves[2] == (50., 120., 25., 0.)             # X at safe_y
    assert moves[3] == (50., 10., 25., 0.)              # then -Y to dock_y
    # the pull-back goes to safe_y, not a fixed distance
    assert moves[6] == (45., 120., 25., -3.)
    # undocking: the gate again right after the docking lock move
    lock = moves.index((45., 120., 25., -2.5))
    assert moves[lock + 1] == (45., 120., 25., -2.5)
    assert moves[lock + 2] == (115., 120., 25., -2.5)
    assert moves[lock + 3] == (115., 15., 25., -2.5)    # 5 mm short
    assert (120., 120., 25., -5.5) in moves             # undock pull-back
    assert_blocking(th)
    # X travel only happens at or behind safe_y; in front of it the only
    # X moves are the dock_x_travel slides inside a dock (Y = dock_y)
    for a, b in zip(moves, moves[1:]):
        if a[0] != b[0] and not (a[1] >= 120. and b[1] >= 120.):
            assert a[1] == b[1] == 10. and abs(b[0] - a[0]) == 5., (a, b)


def test_safe_y_gate_when_already_behind(tmp_path):
    """Toolhead behind safe_y: the gate is a straight Y move to it"""
    printer, den = make(tmp_path, tool_count=3, safe_y=90)
    setup_tools(printer, den)
    printer.toolhead.manual_move([100., 250., 20.], 100.)
    printer.toolhead.moves.clear()
    printer.gcode.run("DD_SELECT_TOOL TOOL=-1")
    moves = [m[0] for m in printer.toolhead.moves]
    assert moves[1][:2] == (100., 90.)                  # gate
    assert moves[2][:2] == (50., 90.)


def test_safe_y_park_and_resume_stay_behind_it(tmp_path):
    printer, den = make(tmp_path, tool_count=3, safe_y=120)
    setup_tools(printer, den)
    printer.add_print_stats().state = 'printing'
    th = printer.toolhead
    printer.gcode.run("T1")
    moves = [m[0] for m in th.moves]
    # back to the saved (100, 100) + offset: X at safe_y, then Y, then Z
    assert moves[-3][:3] == (101., 120., 25.)
    assert moves[-2][:3] == (101., 99.5, 25.)
    assert moves[-1][:3] == (101., 99.5, 20.2)


@pytest.mark.parametrize('opts, problem', [
    ({'safe_y': 400}, "outside the Y axis"),
    ({'safe_y': -5}, "outside the Y axis"),
    ({'safe_y': 60, 'front_dock_max_y': 60}, "greater than front_dock_max_y"),
])
def test_safe_y_startup_validation(tmp_path, opts, problem):
    with pytest.raises(ConfigError, match=problem):
        make(tmp_path, **opts)


def test_safe_y_must_be_behind_saved_docks(tmp_path):
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)                           # docks at Y=10
    den._save()
    path = nest_path(tmp_path)
    cfg = read_cfg(path)
    printer2 = FakePrinter(str(tmp_path / "printer.cfg"))
    with pytest.raises(ConfigError, match="behind the T0 dock"):
        dragons_den.load_config(FakeConfig(printer2, dict(
            BASE_OPTIONS, tool_count=3, safe_y=10)))
        printer2.send_event("klippy:connect")
    assert cfg['dd_tool T1']['dock_y'] == '10'


def test_safe_y_saved_and_checked(tmp_path):
    printer, den = make(tmp_path, tool_count=3, front_dock_max_y=60)
    setup_tools(printer, den)
    g = printer.gcode
    g.run("DD_SET_CONFIG SAFE_Y=110")
    assert read_cfg(nest_path(tmp_path))['dragons_den']['safe_y'] == '110'
    with pytest.raises(CommandError, match="greater than front_dock_max_y"):
        g.run("DD_SET_CONFIG SAFE_Y=50")
    with pytest.raises(CommandError, match="outside the Y axis"):
        g.run("DD_SET_CONFIG SAFE_Y=301")
    # raising the front zone past safe_y is refused too
    den.safe_y = 110.
    with pytest.raises(CommandError, match="greater than front_dock_max_y"):
        g.run("DD_SET_CONFIG FRONT_DOCK_MAX_Y=115")
    g.run("DD_SET_CONFIG SAFE_Y=none")                  # back to automatic
    assert 'safe_y' not in read_cfg(nest_path(tmp_path))['dragons_den']


def test_dock_behind_safe_y_is_refused(tmp_path):
    printer, den = make(tmp_path, tool_count=3, safe_y=100)
    setup_tools(printer, den)
    den.state.docks[1] = [120., 100., None]             # front zone allows it
    with pytest.raises(CommandError, match="not in front of safe_y"):
        printer.gcode.run("T1")
    assert printer.toolhead.moves == []


def test_safe_y_default_from_docks(tmp_path):
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    den.state.docks[2] = [190., 25., None]
    assert den.get_status()['safe_y_effective'] == 95.  # 25 + 70
    den.state.docks[2] = [190., 260., None]
    assert den._safe_y() == 300.                        # capped at Y max


######################################################################
# Per-hotend temperature (DD_SET_TEMP) and PID tuning (DD_PID_TUNE)
######################################################################

def targets(printer):
    return {n: printer.heaters.lookup_heater(n).target
            for n in ('extruder', 'extruder1', 'extruder2')}


def test_set_temp_changes_only_that_hotend(tmp_path):
    printer, den = make_shared(tmp_path, setup=multi_hotend(),
                               tools=tool_sections())
    g = printer.gcode
    g.run("DD_SET_TEMP TOOL=0 TEMP=200")
    g.run("DD_SET_TEMP TOOL=2 TEMP=150")
    g.run("DD_SET_TEMP TOOL=1 TEMP=240")
    assert targets(printer) == {'extruder': 200., 'extruder1': 240.,
                                'extruder2': 150.}
    g.run("DD_SET_TEMP TOOL=1 TEMP=0")            # Off: T1 only
    assert targets(printer) == {'extruder': 200., 'extruder1': 0.,
                                'extruder2': 150.}
    assert "T1 [extruder1] target off" in g.info[-1]
    # the active tool doesn't matter
    assert den.state.active_tool == 0
    status = den.get_status()['tools']
    assert (status['T2']['target'], status['T0']['target']) == (150., 200.)


def test_set_temp_wait_and_errors(tmp_path):
    printer, den = make_shared(tmp_path, setup=multi_hotend(),
                               tools=tool_sections())
    g = printer.gcode
    g.run("DD_SET_TEMP TOOL=2 TEMP=210 WAIT=1")
    assert g.scripts[-1] == ('TEMPERATURE_WAIT SENSOR="extruder2"'
                             ' MINIMUM=208.0')
    with pytest.raises(CommandError, match="needs TEMP"):
        g.run("DD_SET_TEMP TOOL=1")
    with pytest.raises(CommandError, match="invalid tool 5"):
        g.run("DD_SET_TEMP TOOL=5 TEMP=200")


def test_m104_with_tool_index_leaves_others(tmp_path):
    printer, den = make_shared(tmp_path, setup=multi_hotend(),
                               tools=tool_sections())
    g = printer.gcode
    g.run("DD_SET_TEMP TOOL=0 TEMP=190")
    g.run("DD_SET_TEMP TOOL=2 TEMP=170")
    g.run("M104 T1 S230")
    assert targets(printer) == {'extruder': 190., 'extruder1': 230.,
                                'extruder2': 170.}


def test_pid_tune_writes_the_hotends_section(tmp_path):
    printer, den = from_template(tmp_path)
    seen = []
    orig = printer.gcode.handlers['PID_CALIBRATE']
    printer.gcode.handlers['PID_CALIBRATE'] = lambda gcmd: (
        seen.append(den.get_status()['pid_tuning']), orig(gcmd))
    before = read_cfg(nest_path(tmp_path))
    printer.gcode.run("DD_PID_TUNE TOOL=1")            # TEMP defaults 200
    assert printer.pid_runs == [('extruder1', 200.)]
    assert seen == [{'tool': 1, 'heater': 'extruder1', 'target': 200.}]
    assert den.get_status()['pid_tuning'] is None
    after = read_cfg(nest_path(tmp_path))
    e1 = after['extruder1']
    assert (e1['control'], e1['pid_kp'], e1['pid_ki'], e1['pid_kd']) == (
        'pid', '21.500', '1.250', '92.400')
    # only [extruder1] changed: T0's [extruder] PID is untouched
    assert after['extruder'] == before['extruder']
    text = nest_path(tmp_path).read_text()
    start = text.index("\n[extruder1]\n")
    block = text[start:text.index("\n[heater_fan hotend_fan1]\n", start)]
    assert "pid_Kp: 21.500" in block
    assert den.get_status()['pid_result']['saved'] is True
    assert "RESTART Klipper (or FIRMWARE_RESTART)" in printer.gcode.info[-1]


def test_pid_tune_without_saving(tmp_path):
    printer, den = from_template(tmp_path)
    before = nest_path(tmp_path).read_text()
    printer.gcode.run("DD_PID_TUNE TOOL=1 TEMP=235 SAVE=0")
    assert printer.pid_runs == [('extruder1', 235.)]
    assert nest_path(tmp_path).read_text() == before
    assert 'extruder1' in printer.configfile.pending    # for SAVE_CONFIG
    r = den.get_status()['pid_result']
    assert (r['pid_Kp'], r['saved'], r['tool']) == ('21.500', False, 1)
    assert "not saved" in printer.gcode.info[-1]


def test_manual_pid_saved_to_hotend_section(tmp_path):
    """The panel's Save PID button: DD_SET_HOTEND with the PID fields"""
    printer, den = from_template(tmp_path)
    before = read_cfg(nest_path(tmp_path))['extruder1']
    printer.gcode.run("DD_SET_HOTEND TOOL=0 CONTROL=pid PID_KP=25.1"
                      " PID_KI=1.3 PID_KD=101.5")
    cfg = read_cfg(nest_path(tmp_path))
    e0 = cfg['extruder']
    assert (e0['pid_kp'], e0['pid_ki'], e0['pid_kd']) == (
        '25.1', '1.3', '101.5')
    assert cfg['extruder1'] == before                # T1 untouched


######################################################################
# DD_STOW_HOTEND / DD_HOTEND_DROPOFF
######################################################################

@pytest.mark.parametrize('cmd', ["DD_STOW_HOTEND", "DD_HOTEND_DROPOFF"])
def test_stow_hotend_docks_and_parks(tmp_path, cmd):
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)                    # T0 attached
    g, th = printer.gcode, printer.toolhead
    g.run(cmd)
    D, T, L = den.dock_speed, den.travel_speed, den.lock_speed
    assert th.moves == [
        ((100., 100., 25., 0.), den.z_speed),    # z hop
        ((100., 80., 25., 0.), T),               # 1. Y to safe_y
        ((50., 80., 25., 0.), T),                # 2. X to dock_x
        ((50., 10., 25., 0.), D),                # 2. -Y to the dock entry
        ((45., 10., 25., 0.), D),                # 4. X -5 into the lock
        ((45., 10., 25., -3.), L),               # 5. unlock
        ((45., 80., 25., -3.), D),               # 6. back to safe_y
        ((45., 80., 25., -2.5), L),              # 7. lock
        ((150., 150., 25., -2.5), T),            # 8. park at the bed center
    ]
    assert_blocking(th)
    assert den.state.active_tool == -1           # none attached
    assert den.get_status()['active_tool'] == -1
    assert reload_state(tmp_path).active_tool == -1
    assert g.offset_cmds[-1]['MOVE'] == '0'
    # T0's offset is the 0 reference: nothing to undo
    assert "parked, no tool attached" in g.info[-1]


@pytest.mark.parametrize('cmd', ["DD_STOW_HOTEND", "DD_HOTEND_DROPOFF"])
def test_stow_hotend_with_nothing_attached(tmp_path, cmd):
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=-1")
    printer.toolhead.moves.clear()
    printer.gcode.run(cmd)                       # no error
    assert printer.gcode.info[-1] == ("Dragons Den: No hotend currently"
                                      " attached to stow")
    assert printer.toolhead.moves == []


def test_stow_hotend_auto_homes_first(tmp_path):
    printer, den, leveled = unhomed_tools(tmp_path, ('quad_gantry_level',))
    printer.gcode.run("DD_STOW_HOTEND")
    seq = [x for x in printer.gcode.scripts
           if x.startswith(("G28", "QUAD_GANTRY"))]
    assert seq == ["G28", "QUAD_GANTRY_LEVEL", "G28 Z"]
    assert den.state.active_tool == -1
    assert printer.toolhead.moves[-1][0][:2] == (150., 150.)


def test_stow_hotend_undoes_the_offset(tmp_path):
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    printer.gcode.run("T1")
    printer.gcode.run("DD_STOW_HOTEND")
    # reset before docking, still 0,0,0 at the end
    assert printer.gcode.offset_cmds[-1] == {'X': '0.000000', 'Y': '0.000000', 'Z': '0.000000', 'MOVE': '0'}


######################################################################
# Offset isolation: 0,0,0 for every dock / undock / stow
######################################################################

ZERO_OFFSET = {'X': '0.000000', 'Y': '0.000000', 'Z': '0.000000',
               'MOVE': '0'}


def offset_events(th):
    """(index of the event, params) of every SET_GCODE_OFFSET"""
    return [(i, e[1]) for i, e in enumerate(th.events) if e[0] == 'offset']


def move_indexes(th):
    return [i for i, e in enumerate(th.events) if e[0] == 'move']


def test_swap_resets_offsets_first_and_applies_after_undock(tmp_path):
    """Case B, Ti -> Tj: 0,0,0 before the first move, through docking and
    undocking; Tj's offset only after the undock's lock move."""
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    th = printer.toolhead
    printer.gcode.run("T1")
    printer.gcode.run("T2")                      # T1 attached, offset set
    th.events.clear()
    th.moves.clear()
    printer.gcode.run("T0")
    offs = offset_events(th)
    moves = move_indexes(th)
    assert offs[0][1] == ZERO_OFFSET
    assert offs[0][0] < moves[0]                 # before the z hop
    # T0's offset (the reference, 0,0,0) set after the undock lock move
    lock = [i for i in moves if th.events[i][1][:2] == (50., 80.)][-1]
    assert [o for o in offs if o[0] > offs[0][0]] == [
        (offs[-1][0], {'X': '0.000000', 'Y': '0.000000', 'Z': '0.000000',
                       'MOVE': '0'})]
    assert offs[-1][0] > lock
    # every dock / undock move happened while the offset was 0,0,0
    assert all(offs[0][0] < i < offs[-1][0] for i in moves[:-2])


def test_fetch_from_empty_resets_then_applies(tmp_path):
    """Case A, nothing attached -> Tj"""
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    printer.gcode.run("DD_STOW_HOTEND")
    th = printer.toolhead
    th.events.clear()
    printer.gcode.run("T1")
    offs = offset_events(th)
    moves = move_indexes(th)
    assert offs[0] == (offs[0][0], ZERO_OFFSET) and offs[0][0] < moves[0]
    assert offs[-1][1] == {'X': '1.000000', 'Y': '-0.500000',
                           'Z': '0.200000', 'MOVE': '0'}
    # applied after the undock: locked (+0.5 E) and at safe_y
    locked = [i for i in moves if th.events[i][1][:2] == (120., 80.)][-1]
    assert locked < offs[-1][0]
    # then the return to the saved position, with the offset on
    assert offs[-1][0] < moves[-1]


def test_stow_resets_offsets_attached_or_not(tmp_path):
    """Case C: always 0,0,0, also with nothing attached"""
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    printer.gcode.run("T1")
    th = printer.toolhead
    th.events.clear()
    printer.gcode.run("DD_STOW_HOTEND")
    offs = offset_events(th)
    assert offs[0][1] == ZERO_OFFSET and offs[0][0] < move_indexes(th)[0]
    assert offs[-1][1] == ZERO_OFFSET            # left at 0,0,0
    # nothing attached now: DD_STOW_HOTEND / DD_HOTEND_DROPOFF reset anyway
    for cmd in ("DD_STOW_HOTEND", "DD_HOTEND_DROPOFF"):
        printer.gcode.offset_cmds.clear()
        printer.gcode.run(cmd)
        assert printer.gcode.offset_cmds == [ZERO_OFFSET]


def test_test_dock_and_calibration_reset_offsets(tmp_path):
    printer, den = make(tmp_path, tool_count=3)
    setup_tools(printer, den)
    printer.gcode.run("T1")
    th = printer.toolhead
    th.events.clear()
    printer.gcode.run("DD_TEST_DOCK")
    offs = offset_events(th)
    assert offs[0][1] == ZERO_OFFSET and offs[0][0] < move_indexes(th)[0]
    assert printer.gcode.offset_cmds[-1] == ZERO_OFFSET
    printer.gcode.offset_cmds.clear()
    printer.gcode.run("DD_CALIBRATE_DOCKS")
    assert printer.gcode.offset_cmds == [ZERO_OFFSET]
    printer.gcode.run("DD_ABORT")


@pytest.mark.parametrize('swap', [(0, 1), (1, 2), (-1, 2), (2, -1)])
def test_dock_moves_independent_of_offsets(tmp_path, swap):
    """The same dock / undock coordinates whatever offset_x/y/z are"""
    current, target = swap

    def run(sub, offsets):
        printer, den = make(tmp_path / sub, tool_count=3)
        setup_tools(printer, den)
        den.state.offsets = dict(offsets)
        printer.gcode.run("DD_SET_ACTIVE_TOOL TOOL=%d" % (current,))
        printer.toolhead.moves.clear()
        printer.gcode.run("DD_SELECT_TOOL TOOL=%d" % (target,))
        return [m[0] for m in printer.toolhead.moves]
    zero = run("a", {1: [0., 0., 0.], 2: [0., 0., 0.]})
    big = run("b", {1: [3.5, -2.25, 1.5], 2: [-4., 6., -0.75]})
    # everything up to the end of the undock (or park) is identical; only
    # the final return to the print position includes the offset change
    n = len(zero) - (2 if target >= 0 else 0)
    assert big[:n] == zero[:n]
    assert len(big) == len(zero)


######################################################################
# USB camera flips
######################################################################

def test_camera_flip_settings_saved_live(tmp_path):
    printer, den = make(tmp_path)
    st = den.get_status()
    assert (st['camera_flip_x'], st['camera_flip_y']) == (False, False)
    assert st['settings']['camera_flip_x'] is False
    printer.gcode.run("DD_SET_CONFIG CAMERA_FLIP_X=True")
    cfg = read_cfg(nest_path(tmp_path))['dragons_den']
    assert cfg['camera_flip_x'] == 'True'
    # display only: applies at once, no restart needed
    st = den.get_status()
    assert st['camera_flip_x'] is True and st['settings']['camera_flip_x']
    assert not den.restart_pending
    assert 'camera_flip_x' not in st['pending_settings']
    printer.gcode.run("DD_SET_CONFIG CAMERA_FLIP_Y=True CAMERA_FLIP_X=False")
    _, den2 = restart_from_file(tmp_path)
    assert (den2.camera_flip_x, den2.camera_flip_y) == (False, True)
    # mixed with a restart setting: only that one waits for the restart
    printer.gcode.run("DD_SET_CONFIG CAMERA_FLIP_X=True PROBE_START_Z=6")
    assert den.camera_flip_x is True and den.restart_pending
    assert den.get_status()['pending_settings'] == {'probe_start_z': 6.}


@pytest.mark.parametrize('flips', [(False, False), (True, False),
                                   (False, True), (True, True)])
def test_camera_offsets_are_physical_whatever_the_flip(tmp_path, flips):
    """The camera offset is toolhead position minus T0's, in machine
    coordinates; the flips only mirror the picture."""
    printer, den = make(tmp_path, tool_count=2, probe_type='usb_camera',
                        camera_position="150, 20, 10",
                        camera_flip_x=str(flips[0]),
                        camera_flip_y=str(flips[1]))
    setup_tools(printer, den)
    g = printer.gcode
    g.run("DD_CALIBRATE_OFFSETS TOOL=0")
    g.run("DD_JOG X=0.4")                      # centre T0 on the crosshair
    g.run("DD_JOG Y=-0.2")
    g.run("DD_CAMERA_SAVE")
    ref = list(den.state.reference['pos'])
    g.run("DD_ABORT")
    g.run("T1")
    g.run("DD_CALIBRATE_OFFSETS TOOL=1")
    # T1 shows up 1 mm right and 0.5 mm behind: X+ 1, Y+ 0.5 (the jog
    # buttons are physical axes)
    pos = printer.toolhead.get_position()
    g.run("DD_JOG X=1")
    g.run("DD_JOG Y=0.5")
    g.run("DD_CAMERA_SAVE")
    assert den.state.offsets[1] == approx3([
        pos[0] + 1 - ref[0], pos[1] + 0.5 - ref[1], pos[2] - ref[2]])
