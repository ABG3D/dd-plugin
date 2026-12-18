# Dragons Den: automated hotend changer support for Klipper
#
# Copyright (C) 2026  ABG3D
#
# This file may be distributed under the terms of the GNU GPLv3 license.
"""Dragons Den hotend changer.

Provides tool changes (T0..Tn), dock location calibration and tool offset
calibration (eddy, sexball, usb_camera). All interaction happens through
Klipper's G-code action prompts ("// action:prompt_..."), which Mainsail and
Fluidd render natively.

Everything lives in dragons-den/dragonsnest.cfg. Each hotend has its own
[dd_tool T<n>] section (heater/fan mapping, dock sensor pin, dock coordinates,
XYZ offset, pressure advance) next to its hardware sections ([extruder] or
heater-only [extruderN], [heater_fan hotend_fanN]); this module rewrites the
values it calibrates in place and keeps everything else. The rest of the
state (active tool, the T0 reference measurement) lives in a machine-written
block at the bottom: every line of it starts with "#~#", so Klipper reads it
as a comment.

Offset convention: a tool's offset is the toolhead position where that tool's
nozzle reached the reference point minus the position where T0's nozzle did.
It is applied directly as a G-code offset (SET_GCODE_OFFSET), so T0 is always
0,0,0.

Offset isolation: the G-code offset is reset to 0,0,0 before any dock, undock,
stow or calibration motion and stays 0 throughout; the next hotend's offset
is set (absolute, not adjusted) only once it is undocked, locked and back at
safe_y. Dock coordinates, safe_y, dock_extra_y and dock_x_travel never involve
the offsets (the dock moves are toolhead moves in machine coordinates).
"""
import configparser
import hashlib
import logging
import os
import re

VERSION = "0.0.1"

try:
    from . import manual_probe
except ImportError:  # imported outside klippy/extras (unit tests)
    manual_probe = None

KINEMATICS_TYPES = {'fixed_gantry': 'fixed_gantry',
                    'floating_gantry': 'floating_gantry'}
# no_probe: no automated offset calibration; the offsets are the manual
# offset_x/y/z values of each [dd_tool Tn] section
PROBE_TYPES = {'eddy': 'eddy', 'sexball': 'sexball',
               'usb_camera': 'usb_camera', 'no_probe': 'no_probe'}
# Leveling after the automatic G28 of an unhomed tool change: auto picks
# [z_tilt] or [quad_gantry_level], whichever printer.cfg has
LEVELING = {'auto': 'auto', 'none': 'none', 'z_tilt': 'z_tilt',
            'quad_gantry_level': 'quad_gantry_level'}
LEVELING_GCODE = {'z_tilt': 'Z_TILT_ADJUST',
                  'quad_gantry_level': 'QUAD_GANTRY_LEVEL'}
MAX_TOOLS = 32
JOG_STEPS = (0.01, 0.05, 0.1, 1.0, 10.0)
AXES = "xyz"

STATE_MARKER = ("#~# ---- Dragons Nest state (written by dragons_den;"
                " do not edit below) ----")
STATE_PREFIX = "#~#"
DEFAULT_HEADER = [
    "# Dragons Den - Dragons Nest",
    "# The block below is written by dragons_den. Do not edit it by hand.",
]

TOOLCHANGE_STATE = "_dragons_den_toolchange"
NEST_DIR = "dragons-den"
UPDATE_STAMP = ".dd_plugin_version"
NEST_NAME = "dragonsnest.cfg"


def _git_head(repo):
    """Commit id of a git checkout, read from .git without running git."""
    git = os.path.join(repo, ".git")
    try:
        with open(os.path.join(git, "HEAD")) as f:
            head = f.read().strip()
    except (IOError, OSError):
        return None
    if not head.startswith("ref:"):
        return head or None
    ref = head[4:].strip()
    try:
        with open(os.path.join(git, ref)) as f:
            return f.read().strip() or None
    except (IOError, OSError):
        pass
    try:
        with open(os.path.join(git, "packed-refs")) as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2 and parts[1] == ref:
                    return parts[0]
    except (IOError, OSError):
        pass
    return None


def code_version():
    """Identifies the installed plugin: the git commit of the dd-plugin
    checkout this module is linked from, else a hash of the module files."""
    here = os.path.realpath(__file__)
    repo = os.path.dirname(os.path.dirname(os.path.dirname(here)))
    head = _git_head(repo)
    if head:
        return head
    digest = hashlib.sha1()
    for name in ("dragons_den.py", "dd_tool.py"):
        try:
            with open(os.path.join(os.path.dirname(here), name), 'rb') as f:
                digest.update(f.read())
        except (IOError, OSError):
            pass
    return "sha1:" + digest.hexdigest()


def _num(value):
    """Format a number for prompts and G-code: 0.100 -> 0.1, 10.0 -> 10"""
    return ("%.3f" % (value,)).rstrip('0').rstrip('.')


def _xyz(pos):
    return "X=%.3f Y=%.3f Z=%.3f" % (pos[0], pos[1], pos[2])


######################################################################
# dragonsnest.cfg persistence
######################################################################

class NestError(Exception):
    pass


class NestState:
    """In-memory copy of everything persisted to dragonsnest.cfg."""
    def __init__(self):
        self.active_tool = -1
        self.docks = {}        # tool -> [x, y, z or None]
        self.offsets = {}      # tool -> [x, y, z]
        self.reference = None  # {'method': probe_type, 'pos': [x, y, z]}
        self.paper_ref_z = None  # T0 paper Z-test result

    def offset(self, tool):
        if tool is None or tool <= 0:
            return [0., 0., 0.]
        return list(self.offsets.get(tool, [0., 0., 0.]))


TOOL_SECTION = "dd_tool T%d"
LEGACY_TOOL_SECTION = "dragons_den T%d"
TOOL_SECTION_RE = re.compile(r"^(dd_tool|dragons_den)\s+[Tt](\d+)$")


def _fmt6(value):
    """Coordinates and offsets: 6 decimals, trailing zeros dropped"""
    text = ("%.6f" % (value,)).rstrip('0').rstrip('.')
    return "0" if text in ("-0", "") else text


def _apply_settings(user, section, values):
    """Set `key: value` options of [section] in the user lines.

    An existing option line is replaced; a commented-out one ("#key: ...")
    is uncommented in place; otherwise the option is added at the end of the
    section. None comments an option out. A missing section is appended.
    Option names match case-insensitively, as in Klipper."""
    user = list(user)
    header = "[%s]" % (section,)
    start = next((i for i, l in enumerate(user)
                  if l.strip().lower() == header.lower()), None)
    if start is None:
        if all(v is None for v in values.values()):
            return user
        while user and not user[-1].strip():
            user.pop()
        user += ["", header]
        start = len(user) - 1
    end = next((i for i in range(start + 1, len(user))
                if user[i].strip().startswith('[')), len(user))
    for key, value in values.items():
        new_line = "%s: %s" % (key, value)
        pattern = re.compile(r"^\s*(#\s*)?%s\s*[:=]" % (re.escape(key),),
                             re.I)
        matches = [i for i in range(start + 1, end)
                   if pattern.match(user[i])]
        active = [i for i in matches if not user[i].lstrip()
                  .startswith('#')]
        if value is None:
            for i in active:
                user[i] = "#%s:" % (key,)
            continue
        if active:
            user[active[0]] = new_line
        elif matches:
            user[matches[0]] = new_line
        else:
            last = start
            for i in range(start + 1, end):
                if user[i].strip() and not user[i].lstrip().startswith('#'):
                    last = i
            user.insert(last + 1, new_line)
            end += 1
    return user


class NestStore:
    """Reads and writes dragons-den/dragonsnest.cfg.

    The user part (everything above the state marker) is real Klipper
    config: options are rewritten in place, every other line (comments,
    other sections) is kept verbatim. Dock coordinates and offsets live in
    each hotend's [dd_tool T<n>] section; the "#~#" block at the bottom holds
    the rest of the state. Writes are atomic (temp file + rename) and follow
    symlinks; the folder is created when missing.
    """
    def __init__(self, path):
        self.path = path

    def _read_lines(self):
        try:
            with open(self.path, 'r') as f:
                return f.read().splitlines()
        except (IOError, OSError):
            return None

    @staticmethod
    def _split(lines):
        user, body = [], []
        in_state = False
        for line in lines:
            if line.strip() == STATE_MARKER:
                in_state = True
                continue
            if in_state and line.startswith(STATE_PREFIX):
                body.append(line[len(STATE_PREFIX):].strip())
            else:
                user.append(line)
        return user, body

    @staticmethod
    def _parse_user(user):
        cp = configparser.ConfigParser(
            interpolation=None, strict=False,
            inline_comment_prefixes=('#', ';'))
        cp.optionxform = str.lower
        cp.read_string("\n".join(user))
        return cp

    def read_sections(self):
        """{section: {option: value}} of the user part, as Klipper would
        read this file (comments dropped, option names lowercase)."""
        lines = self._read_lines()
        if not lines:
            return {}
        user, _ = self._split(lines)
        try:
            cp = self._parse_user(user)
        except configparser.Error as e:
            raise NestError("Unable to parse %s: %s" % (self.path, e))
        return {sec: dict(cp.items(sec)) for sec in cp.sections()}

    def load(self):
        state = NestState()
        lines = self._read_lines()
        if not lines:
            return state
        user, body = self._split(lines)
        cp = configparser.ConfigParser(interpolation=None)
        try:
            cp.read_string("\n".join(body))
            if cp.has_section('state'):
                state.active_tool = cp.getint('state', 'active_tool',
                                              fallback=-1)
            if cp.has_section('reference'):
                state.reference = {
                    'method': cp.get('reference', 'method'),
                    'pos': [cp.getfloat('reference', a) for a in AXES]}
            if cp.has_section('paper_reference'):
                state.paper_ref_z = cp.getfloat('paper_reference', 'z')
            # Older files kept docks and offsets in the state block
            for section in cp.sections():
                parts = section.split()
                if len(parts) != 2 or parts[0] != 'tool':
                    continue
                self._load_tool(state, int(parts[1].lstrip('Tt')),
                                dict(cp.items(section)))
            # [dd_tool T<n>] (and the older [dragons_den T<n>]) win
            ucp = self._parse_user(user)
            found = []
            for section in ucp.sections():
                m = TOOL_SECTION_RE.match(section.strip())
                if m:
                    found.append((m.group(1) == 'dd_tool', int(m.group(2)),
                                  dict(ucp.items(section))))
            for _, tool, opts in sorted(found, key=lambda f: f[0]):
                self._load_tool(state, tool, opts)
        except (configparser.Error, ValueError) as e:
            raise NestError("Unable to parse %s: %s" % (self.path, e))
        return state

    @staticmethod
    def _load_tool(state, tool, opts):
        def num(key):
            v = opts.get(key)
            return None if v is None or v.strip() == '' else float(v)
        if num('dock_x') is not None and num('dock_y') is not None:
            state.docks[tool] = [num('dock_x'), num('dock_y'), num('dock_z')]
        offset = [num('offset_' + a) for a in AXES]
        if tool > 0 and all(v is not None for v in offset):
            state.offsets[tool] = offset

    @staticmethod
    def encode(state):
        body = ["[state]",
                "version = %s" % (VERSION,),
                "active_tool = %d" % (state.active_tool,)]
        if state.reference is not None:
            body += ["", "[reference]",
                     "method = %s" % (state.reference['method'],)]
            body += ["%s = %.6f" % (a, v)
                     for a, v in zip(AXES, state.reference['pos'])]
        if state.paper_ref_z is not None:
            body += ["", "[paper_reference]",
                     "z = %.6f" % (state.paper_ref_z,)]
        return body

    @staticmethod
    def tool_section_in(user, tool):
        """The hotend's section name: an existing [dd_tool Tn] or legacy
        [dragons_den Tn] section, else a new [dd_tool Tn]."""
        heads = set(l.strip().lower() for l in user)
        for name in (TOOL_SECTION, LEGACY_TOOL_SECTION):
            if ("[%s]" % (name % (tool,),)).lower() in heads:
                return name % (tool,)
        return TOOL_SECTION % (tool,)

    def tool_section(self, tool):
        user, _ = self._split(self._read_lines() or [])
        return self.tool_section_in(user, tool)

    @classmethod
    def tool_values(cls, state, tool, new_section):
        values = {}
        if new_section:
            values['tool_number'] = str(tool)
        dock = state.docks.get(tool)
        if dock is not None:
            values['dock_x'] = _fmt6(dock[0])
            values['dock_y'] = _fmt6(dock[1])
            values['dock_z'] = None if dock[2] is None else _fmt6(dock[2])
        if tool == 0 or tool in state.offsets:
            for a, v in zip(AXES, state.offset(tool)):
                values['offset_' + a] = _fmt6(v)
        return values

    def save(self, state, sections=None):
        """Write the state: docks/offsets into each hotend's [dd_tool Tn]
        section, the rest into the state block. `sections` ({section:
        {key: value}}) are written in the same atomic update."""
        lines = self._read_lines()
        if lines is None:
            lines = list(DEFAULT_HEADER)
        user, _ = self._split(lines)
        tools = set(state.docks) | set(state.offsets)
        if tools:
            tools.add(0)        # T0 shows its 0, 0, 0 reference offset
        for tool in sorted(tools):
            name = self.tool_section_in(user, tool)
            new = ("[%s]" % (name,)).lower() not in set(
                l.strip().lower() for l in user)
            user = _apply_settings(user, name,
                                   self.tool_values(state, tool, new))
        for section, values in (sections or {}).items():
            user = _apply_settings(user, section, values)
        self._write(user, self.encode(state))

    def update_settings(self, section, values):
        self.update_sections({section: values})

    def update_sections(self, sections):
        """Set options in several sections with one write; the state block
        is kept as it is."""
        lines = self._read_lines()
        if lines is None:
            lines = list(DEFAULT_HEADER)
        user, body = self._split(lines)
        for section, values in sections.items():
            user = _apply_settings(user, section, values)
        self._write(user, body)

    def _write(self, user, body):
        user = list(user)
        while user and not user[-1].strip():
            user.pop()
        out = user
        if body:
            out = user + ["", STATE_MARKER]
            out += [(STATE_PREFIX + " " + l) if l else STATE_PREFIX
                    for l in body]
        real = os.path.realpath(self.path)
        folder = os.path.dirname(real)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
        tmp = real + ".tmp"
        with open(tmp, 'w') as f:
            f.write("\n".join(out) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, real)


######################################################################
# Main module
######################################################################

class DragonsDen:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        self.toolhead = None
        # Core parameters
        self.tool_count = config.getint('tool_count', 2, minval=1,
                                        maxval=MAX_TOOLS)
        self.kinematics_type = config.getchoice(
            'kinematics_type', KINEMATICS_TYPES, 'fixed_gantry')
        self.floating = self.kinematics_type == 'floating_gantry'
        self.dock_x_travel = config.getfloat('dock_x_travel', -5.0)
        self.lock_retract_dist = config.getfloat('lock_retract_dist', 3.0,
                                                 minval=0.)
        # Extruder move that locks the hotend after a pickup, and resets
        # the lock mechanism after a drop-off
        self.lock_engage_dist = config.getfloat('lock_engage_dist', 0.5,
                                                minval=0.)
        # Tool changes on an unhomed printer: G28, then this leveling
        self.auto_home_leveling = config.getchoice(
            'auto_home_leveling', LEVELING, 'auto')
        self.clear_y_dist = config.getfloat('clear_y_dist', 70.0, above=0.)
        # Calibration stores the entry point (bolt heads flush with the dock
        # entry holes); docking pushes this much further -Y to seat them
        self.dock_extra_y = config.getfloat('dock_extra_y', 0., minval=0.)
        # Undocking stops this far short of the dock entry (dock_y + this)
        # to unlock, then moves fully in (dock_y - dock_extra_y)
        self.undock_pre_entry_offset = config.getfloat(
            'undock_pre_entry_offset', 5., minval=0.)
        # Panel dashboard layout: "<card>:<width>:<height>,...", saved by
        # DD_SAVE_LAYOUT (read here so Klipper accepts the option)
        self.panel_layout = config.get('panel_layout', '').strip()
        # Docks sit on a front-mounted dock bar (low Y). Defaults to the
        # front half of the Y axis when not set.
        self.front_dock_max_y = config.getfloat('front_dock_max_y', None)
        # Y line behind the docks: every drop-off and pick-up starts with a
        # move to it, and X travel happens only there or further back.
        # Unset: the deepest dock's Y + clear_y_dist
        self.safe_y = config.getfloat('safe_y', None)
        self.probe_type = config.getchoice('probe_type', PROBE_TYPES,
                                           'usb_camera')
        # Motion
        self.travel_speed = config.getfloat('travel_speed', 150., above=0.)
        self.dock_speed = config.getfloat('dock_speed', 50., above=0.)
        self.verify_speed = config.getfloat('verify_speed', 10., above=0.)
        self.z_speed = config.getfloat('z_speed', 15., above=0.)
        self.jog_speed = config.getfloat('jog_speed', 50., above=0.)
        self.lock_speed = config.getfloat('lock_speed', 20., above=0.)
        self.z_hop = config.getfloat('z_hop', 5., minval=0.)
        # One extruder stays on the toolhead for every hotend. "extruder"
        # is the older name of the option and still accepted.
        self.extruder_name = config.get(
            'shared_extruder', config.get('extruder', 'extruder')).strip()
        self.wait_for_temp = config.getboolean('wait_for_temp', True)
        self.temp_tolerance = config.getfloat('temp_tolerance', 2., minval=0.)
        self.redirect_temp_commands = config.getboolean(
            'redirect_temp_commands', True)
        # After an update of this plugin (Moonraker update manager or a
        # git pull), run FIRMWARE_RESTART once so MCUs and host resync
        self.firmware_restart_on_update = config.getboolean(
            'firmware_restart_on_update', True)
        self.pheaters = self.printer.load_object(config, 'heaters')
        self.tools = {}             # tool -> ToolParams, filled at connect
        self._base_tuning = {}      # extruder PA / retraction defaults
        self._orig_temp_cmds = {}
        self._lock_tool = None      # hotend being locked / unlocked
        self.updated_from = None    # previous version, after an update
        self.pid_tuning = None      # {'tool', 'heater', 'target'} while running
        self.pid_result = None      # last DD_PID_TUNE result
        self._file_sections = {}    # dragonsnest.cfg sections, as saved
        self._running_config = {}   # the config Klipper started with
        self.config_conflicts = []
        register_t = config.getboolean('register_t_commands', True)
        self.register_t = register_t
        self.tool_macros = {}       # tool -> ToolMacroStatus
        # sexball
        self.ball_od = config.getfloat('ball_od', 0., minval=0.)
        self.ball_center = config.getfloatlist('ball_center', None)
        if self.ball_center is not None and len(self.ball_center) not in (2,
                                                                         3):
            raise config.error("ball_center must be 'x, y' or 'x, y, z'")
        self.ball_clearance = config.getfloat('ball_clearance', 5., minval=0.)
        # eddy
        self.eddy_xy_target = config.getfloatlist('eddy_xy_target', None,
                                                  count=2)
        self.eddy_z_point = config.getfloatlist('eddy_z_point', None, count=2)
        self.eddy_probe_method = config.get('eddy_probe_method', 'tap').strip()
        self.probe_start_z = config.getfloat('probe_start_z', 5., above=0.)
        # usb_camera
        self.camera_position = config.getfloatlist('camera_position', None,
                                                   count=3)
        self.camera_url = config.get('camera_url', '/webcam/?action=stream')
        self.camera_circle_px = config.getint('camera_circle_px', 60,
                                              minval=1)
        # Mirror the camera image in the panel (display only: offsets are
        # always the toolhead positions, whatever the picture shows)
        self.camera_flip_x = config.getboolean('camera_flip_x', False)
        self.camera_flip_y = config.getboolean('camera_flip_y', False)
        # Paper Z-test (Z-only offset by manual probe)
        self.paper_test_point = config.getfloatlist('paper_test_point', None,
                                                    count=2)
        if self.probe_type == 'sexball' and self.ball_od <= 0.:
            raise config.error(
                "ball_od (caliper measurement) must be set when probe_type"
                " is sexball")
        # Persistence
        nest_file = config.get('nest_file', None)
        if nest_file is None:
            main_cfg = self.printer.get_start_args().get('config_file', '')
            base = os.path.dirname(main_cfg)
            nest_file = os.path.join(base, NEST_DIR, NEST_NAME)
            legacy = os.path.join(base, NEST_NAME)
            if not os.path.exists(nest_file) and os.path.exists(legacy):
                logging.warning("dragons_den: using %s; move it to %s/ and"
                                " include %s/%s", legacy, NEST_DIR,
                                NEST_DIR, NEST_NAME)
                nest_file = legacy
        self.nest = NestStore(os.path.expanduser(nest_file))
        try:
            self.state = self.nest.load()
        except NestError as e:
            logging.exception("dragons_den: %s", e)
            raise config.error(str(e))
        if self.state.active_tool >= self.tool_count:
            self.state.active_tool = -1
        # Every hotend has explicit offset_x/y/z (0 until calibrated or set
        # by hand), so they show up in dragonsnest.cfg for manual editing
        for tool in range(1, self.tool_count):
            self.state.offsets.setdefault(tool, [0., 0., 0.])
        # Wizard state
        self._wizard = None
        self._prompt_state = None   # mirror of the open prompt for the panel
        self.jog_step = 1.0
        self.restart_pending = False
        self.pending_settings = {}  # saved by DD_SET_CONFIG, not yet loaded
        # Hardware sensors (all optional). Pins work like endstop/button
        # pins: triggered means a hotend is seated. "!" inverts, "^" pulls up.
        self.toolhead_sensor_pin = config.get('toolhead_sensor_pin', None)
        # Builds without dock sensors set dock_sensors_enabled: False. The
        # pin options are still read (Klipper rejects unread options) but
        # not registered, so leftover pins do not need wiring.
        self.dock_sensors_enabled = config.getboolean('dock_sensors_enabled',
                                                      True)
        # Single sensors can be switched off too (the pin stays configured)
        self.toolhead_sensor_enabled = config.getboolean(
            'toolhead_sensor_enabled', True)
        # Mainsail's dashboard colours T<n> buttons from gcode_macro T<n>
        # color / active: publish those for the native T commands
        self.mainsail_tool_colors = config.getboolean('mainsail_tool_colors',
                                                      True)
        # Per-hotend [dd_tool T<n>] sections (older name: [dragons_den T<n>])
        self.tool_sections = {}
        has_section = getattr(config, 'has_section', lambda name: False)
        for tool in range(MAX_TOOLS):
            for fmt in (TOOL_SECTION, LEGACY_TOOL_SECTION):
                name = fmt % (tool,)
                if not has_section(name):
                    continue
                if tool >= self.tool_count:
                    raise config.error("[%s] is beyond tool_count %d"
                                       % (name, self.tool_count))
                if tool in self.tool_sections:
                    raise config.error(
                        "T%d is defined twice: [%s] and [%s]; keep [%s]"
                        % (tool, TOOL_SECTION % (tool,),
                           LEGACY_TOOL_SECTION % (tool,), TOOL_SECTION
                           % (tool,)))
                params = self.printer.load_object(config, name)
                params.section = name
                self.tool_sections[tool] = params
        self.dock_sensor_pins = {}
        self.dock_sensor_enabled = {}
        for tool in range(self.tool_count):
            pin = config.get('dock_sensor_pin_t%d' % (tool,), None)
            flag = config.getboolean(DOCK_ENABLED % (tool,), None)
            params = self.tool_sections.get(tool)
            if params is not None and params.dock_sensor_pin:
                pin = params.dock_sensor_pin   # [dd_tool Tn] wins
            if params is not None and params.dock_sensor_enabled is not None:
                flag = params.dock_sensor_enabled
            if pin:
                self.dock_sensor_pins[tool] = pin
            self.dock_sensor_enabled[tool] = flag is not False
        self.pause_on_detach = config.getboolean('pause_on_detach', True)
        self.detach_gcode = config.get('detach_gcode', '')
        self.sensor_settle_time = config.getfloat('sensor_settle_time', 0.3,
                                                  minval=0.)
        self.toolhead_present = None   # None: no toolhead sensor
        self.dock_present = {}         # tool -> bool, only sensed docks
        self.detached = False          # tool lost unexpectedly mid-print
        self._changing = False         # a tool change is moving the tools
        self._ready = False
        if self.toolhead_sensor_pin and self.toolhead_sensor_enabled:
            buttons = self.printer.load_object(config, 'buttons')
            self.toolhead_present = False
            buttons.register_buttons([self.toolhead_sensor_pin],
                                     self._toolhead_sensor_cb)
        if self.dock_sensors_enabled and self.dock_sensor_pins:
            buttons = self.printer.load_object(config, 'buttons')
            for tool, pin in sorted(self.dock_sensor_pins.items()):
                if not self.dock_sensor_enabled[tool]:
                    continue        # switched off: pin not registered
                self.dock_present[tool] = False
                buttons.register_buttons([pin], self._make_dock_cb(tool))
        # Events and commands
        self.printer.register_event_handler("klippy:connect",
                                            self._handle_connect)
        self.printer.register_event_handler("klippy:ready",
                                            self._handle_ready)
        cmds = [
            ('DD_SELECT_TOOL', self.cmd_DD_SELECT_TOOL,
             "Dock the active tool and pick up TOOL (-1 parks only)"),
            ('DD_CHANGE_TOOL', self.cmd_DD_SELECT_TOOL,
             "Alias of DD_SELECT_TOOL"),
            ('DD_STOW_HOTEND', self.cmd_DD_STOW_HOTEND,
             "Dock the attached hotend and park, without picking one up"),
            ('DD_HOTEND_DROPOFF', self.cmd_DD_STOW_HOTEND,
             "Alias of DD_STOW_HOTEND"),
            ('DD_SET_ACTIVE_TOOL', self.cmd_DD_SET_ACTIVE_TOOL,
             "Tell Dragons Den which tool is attached (no motion)"),
            ('DD_SET_OFFSET', self.cmd_DD_SET_OFFSET,
             "Manually set a tool offset relative to T0"),
            ('DD_CALIBRATE_DOCKS', self.cmd_DD_CALIBRATE_DOCKS,
             "Start the dock location calibration wizard"),
            ('DD_CALIBRATE_OFFSETS', self.cmd_DD_CALIBRATE_OFFSETS,
             "Start the tool offset calibration wizard"),
            ('DD_JOG', self.cmd_DD_JOG,
             "Relative jog used by the Dragons Den wizards"),
            ('DD_JOG_STEP', self.cmd_DD_JOG_STEP,
             "Set the wizard jog step in mm"),
            ('DD_RESPOND', self.cmd_DD_RESPOND,
             "Button handler for Dragons Den prompts"),
            ('DD_CAMERA_SAVE', self.cmd_DD_CAMERA_SAVE,
             "Save the current tool position in usb_camera calibration"),
            ('DD_ABORT', self.cmd_DD_ABORT,
             "Abort the running Dragons Den wizard"),
            ('DD_STATUS', self.cmd_DD_STATUS,
             "Report Dragons Den docks, offsets and active tool"),
            ('DD_TEST_DOCK', self.cmd_DD_TEST_DOCK,
             "Slowly dock the active tool to verify its dock position"),
            ('DD_PAPER_TEST', self.cmd_DD_PAPER_TEST,
             "Measure a tool's Z offset with a manual paper test"),
            ('DD_SET_CONFIG', self.cmd_DD_SET_CONFIG,
             "Write [dragons_den] settings to dragonsnest.cfg"),
            ('DD_SET_HOTEND', self.cmd_DD_SET_HOTEND,
             "Set a hotend's heater, fan, PID, pins and tuning"),
            ('DD_SET_TOOL_PARAMS', self.cmd_DD_SET_HOTEND,
             "Alias of DD_SET_HOTEND"),
            ('DD_PID_TUNE', self.cmd_DD_PID_TUNE,
             "PID-tune a hotend's own heater; SAVE=1 writes dragonsnest.cfg"),
            ('DD_SET_TEMP', self.cmd_DD_SET_TEMP,
             "Set one hotend's heater target (other hotends unchanged)"),
            ('DD_PID_CALIBRATE', self.cmd_DD_PID_CALIBRATE,
             "PID-tune a hotend's heater and save it to dragonsnest.cfg"),
            ('DD_QUERY_SENSORS', self.cmd_DD_QUERY_SENSORS,
             "Report every Dragons Den, filament and probe sensor"),
            ('DD_SET_DOCK', self.cmd_DD_SET_DOCK,
             "Set a dock entry point by hand and save it"),
            ('DD_SAVE_LAYOUT', self.cmd_DD_SAVE_LAYOUT,
             "Save the panel's dashboard layout to dragonsnest.cfg"),
        ]
        for name, func, desc in cmds:
            self.gcode.register_command(name, func, desc=desc)
        if register_t:
            for tool in range(self.tool_count):
                self.gcode.register_command(
                    "T%d" % (tool,), self._make_tool_cmd(tool),
                    desc="Dragons Den: change to tool T%d" % (tool,))

    def _handle_connect(self):
        self.toolhead = self.printer.lookup_object('toolhead')
        extruder = self.printer.lookup_object(self.extruder_name, None)
        if extruder is None or not hasattr(extruder, 'get_heater'):
            raise self.printer.config_error(
                "dragons_den: shared_extruder '%s' is not an extruder"
                % (self.extruder_name,))
        heaters = set(self.pheaters.get_all_heaters())
        for tool in range(self.tool_count):
            params = self.tool_sections.get(tool)
            if params is None:
                params = ToolParams(tool)
            if params.extruder not in (None, self.extruder_name):
                raise self.printer.config_error(
                    "[dd_tool T%d] extruder: %s - all hotends share"
                    " shared_extruder '%s' for filament motion. Give T%d its"
                    " own heater with heater: instead."
                    % (tool, params.extruder, self.extruder_name, tool))
            params.extruder = self.extruder_name
            if params.heater is None:
                params.heater = self._default_heater(tool, heaters)
            err = self._heater_problem(tool, params.heater)
            if err:
                raise self.printer.config_error(err)
            if params.fan is None:
                params.fan = self._default_fan(tool)
            err = self._fan_problem(tool, params.fan, params.heater)
            if err:
                raise self.printer.config_error(err)
            self.tools[tool] = params
        if self.redirect_temp_commands and any(
                p.heater != self.extruder_name for p in self.tools.values()):
            for name in ('M104', 'M109'):
                self._orig_temp_cmds[name] = self.gcode.register_command(
                    name, None)
                self.gcode.register_command(
                    name, self._make_temp_cmd(name, name == 'M109'))
        self._install_extrude_gate(extruder)
        err = self._safe_y_problem(self.safe_y, self.front_dock_max_y)
        if err:
            raise self.printer.config_error("dragons_den: " + err)
        if self.auto_home_leveling in LEVELING_GCODE and \
                self.printer.lookup_object(self.auto_home_leveling,
                                           None) is None:
            raise self.printer.config_error(
                "dragons_den: auto_home_leveling: %s needs a [%s] section"
                " in printer.cfg (or use auto / none)"
                % (self.auto_home_leveling, self.auto_home_leveling))
        self.tool_macros = {}
        if self.mainsail_tool_colors and self.register_t:
            for tool in range(self.tool_count):
                name = "gcode_macro T%d" % (tool,)
                if self.printer.lookup_object(name, None) is None:
                    self.tool_macros[tool] = ToolMacroStatus(self, tool)
                    self.printer.add_object(name, self.tool_macros[tool])

    def _tool_macro_status(self, tool):
        """gcode_macro T<n> as Mainsail reads it: color is bare hex"""
        color = self._tool_params(tool).color
        return {'color': color or '',
                'active': tool == self.state.active_tool
                and not self.detached}

    def _sync_tool_macros(self):
        """Your own [gcode_macro T<n>] with variable_color/variable_active:
        keep those in step with the colors and the active tool."""
        if not self.mainsail_tool_colors:
            return
        for tool in range(self.tool_count):
            if tool in self.tool_macros:
                continue
            macro = self.printer.lookup_object("gcode_macro T%d" % (tool,),
                                               None)
            variables = getattr(macro, 'variables', None)
            if not isinstance(variables, dict):
                continue
            status = self._tool_macro_status(tool)
            new = dict(variables)
            for key in ('color', 'active'):
                if key in new:
                    new[key] = status[key]
            if new != variables:
                macro.variables = new

    def _handle_ready(self):
        self._ready = True
        eventtime = self.reactor.monotonic()
        self._reload_file_sections()
        configfile = self.printer.lookup_object('configfile', None)
        if configfile is not None:
            raw = configfile.get_status(eventtime).get('config', {})
            self._running_config = {
                sec.lower(): {k.lower(): str(v) for k, v in opts.items()}
                for sec, opts in raw.items()}
            self._check_config_conflicts(eventtime)
        ext = self.printer.lookup_object(self.extruder_name).get_status(
            eventtime)
        self._base_tuning = {
            'pressure_advance': ext.get('pressure_advance', 0.),
            'smooth_time': ext.get('smooth_time', 0.04)}
        fw = self.printer.lookup_object('firmware_retraction', None)
        if fw is not None:
            st = fw.get_status(eventtime)
            for key in RETRACT_KEYS:
                if key in st:
                    self._base_tuning[key] = st[key]
        if self.toolhead_present is not None:
            # Give the MCU a moment to report the initial pin states
            self.reactor.register_callback(self._sensor_event,
                                           self.reactor.monotonic() + 1.)
        self._sync_tool_macros()
        self._check_update()

    def _update_stamp_path(self):
        return os.path.join(os.path.dirname(self.nest.path), UPDATE_STAMP)

    def _check_update(self):
        """FIRMWARE_RESTART once when the plugin code changed since the
        last start. The new version is recorded before the restart, so the
        restart cannot repeat; a first start only records it."""
        try:
            version = code_version()
        except Exception:
            logging.exception("dragons_den: unable to read the plugin version")
            return
        path = self._update_stamp_path()
        try:
            with open(path, 'r') as f:
                old = f.read().strip()
        except (IOError, OSError):
            old = None
        if old == version:
            return
        try:
            folder = os.path.dirname(path)
            if folder and not os.path.isdir(folder):
                os.makedirs(folder)
            tmp = path + ".tmp"
            with open(tmp, 'w') as f:
                f.write(version + "\n")
            os.replace(tmp, path)
        except (IOError, OSError):
            # Without a record a restart could loop: skip it
            logging.exception("dragons_den: unable to write %s", path)
            return
        self.updated_from = old
        if old is None or not self.firmware_restart_on_update:
            return
        if self._is_printing():
            self._respond("plugin updated; FIRMWARE_RESTART skipped because"
                          " a print is running")
            return
        self._respond("plugin updated (%s -> %s): FIRMWARE_RESTART to resync"
                      " the MCUs" % (old[:10], version[:10]))
        logging.info("dragons_den: updated %s -> %s, FIRMWARE_RESTART",
                     old, version)
        self.reactor.register_callback(self._firmware_restart,
                                       self.reactor.monotonic() + 2.)

    def _firmware_restart(self, eventtime=None):
        try:
            self.gcode.run_script("FIRMWARE_RESTART")
        except Exception:
            logging.exception("dragons_den: FIRMWARE_RESTART failed")

    def _make_tool_cmd(self, tool):
        def cmd(gcmd):
            self.change_tool(tool)
        return cmd

    ##################################################################
    # Toolhead / dock sensors and automatic tool detection
    ##################################################################

    def _toolhead_sensor_cb(self, eventtime, state):
        self.toolhead_present = bool(state)
        self._sensor_changed()

    def _make_dock_cb(self, tool):
        def cb(eventtime, state):
            self.dock_present[tool] = bool(state)
            self._sensor_changed()
        return cb

    def _sensor_changed(self):
        if self._ready:
            self.reactor.register_callback(self._sensor_event)

    def _sensor_tool(self):
        """What the sensors say is on the toolhead.

        Returns None without a toolhead sensor, ('none', -1) when the
        toolhead is empty, ('attached', T) when the tool is known and
        ('unknown', -1) when a hotend is seated but the dock sensors cannot
        tell which one. A seated hotend is identified as the only sensed
        dock that is empty; otherwise the active tool is kept if the dock
        sensors do not contradict it."""
        if self.toolhead_present is None:
            return None
        if not self.toolhead_present:
            return ('none', -1)
        empty = [t for t, seated in sorted(self.dock_present.items())
                 if not seated]
        if len(empty) == 1:
            return ('attached', empty[0])
        cur = self.state.active_tool
        if cur >= 0 and (cur in empty or cur not in self.dock_present):
            return ('attached', cur)
        return ('unknown', -1)

    def _tool_state(self):
        """attached | none | detached | unknown (sensors disagree)"""
        if self.detached:
            return 'detached'
        cur = self.state.active_tool
        res = self._sensor_tool()
        if res is not None and not self._changing and (
                res[0] == 'unknown' or res[1] != cur):
            return 'unknown'
        return 'attached' if cur >= 0 else 'none'

    def _is_printing(self):
        now = self.reactor.monotonic()
        stats = self.printer.lookup_object('print_stats', None)
        if stats is not None:
            return stats.get_status(now).get('state') == 'printing'
        idle = self.printer.lookup_object('idle_timeout', None)
        return idle is not None and \
            idle.get_status(now).get('state') == 'Printing'

    def _sensor_event(self, eventtime=None):
        """Re-evaluate the sensors (reactor callback, not a G-code command).

        Tool changes and wizards move tools on purpose, so they are left
        alone; their own checks run when they finish."""
        if not self._ready or self._changing or self._wizard is not None:
            return
        try:
            res = self._sensor_tool()
            if res is None:
                return
            kind, tool = res
            cur = self.state.active_tool
            if kind == 'none':
                if cur < 0 or self.detached:
                    return
                if self._is_printing():
                    self._handle_detach(cur)
                else:
                    self._adopt_tool(-1, "T%d removed from the toolhead"
                                     % (cur,))
            elif kind == 'attached':
                was_detached = self.detached
                self.detached = False
                if tool != cur:
                    self._adopt_tool(tool, "T%d detected on the toolhead"
                                     % (tool,))
                elif was_detached:
                    self._respond("T%d re-attached" % (tool,))
        except Exception:
            logging.exception("dragons_den: sensor handling failed")

    def _adopt_tool(self, tool, message):
        """Record a tool attached or removed by hand and set the G-code
        offset to the new one's (0,0,0 for none; no motion)."""
        self.state.active_tool = tool
        self._save()
        off = self.state.offset(tool) if tool >= 0 else [0., 0., 0.]
        self.gcode.run_script("SET_GCODE_OFFSET X=%.6f Y=%.6f Z=%.6f MOVE=0"
                              % tuple(off))
        if tool >= 0:
            self._apply_tool_tuning(tool, run=self.gcode.run_script)
        self._respond(message)

    def _handle_detach(self, tool):
        self.detached = True
        msg = "T%d detached from the toolhead!" % (tool,)
        self.gcode.respond_raw("!! Dragons Den: " + msg)
        self._prompt("Dragons Den: tool detached", [
            ('text', msg + (" The print is paused." if self.pause_on_detach
                            else "")),
            ('text', "Re-attach T%d by hand (it is detected automatically),"
                     " check the print, then RESUME." % (tool,))],
            footer=[("Close", self._action('close'), "primary")])
        script = self.detach_gcode.strip()
        if self.pause_on_detach:
            pause_resume = self.printer.lookup_object('pause_resume', None)
            if pause_resume is not None:
                pause_resume.send_pause_command()
            script = "PAUSE" + ("\n" + script if script else "")
        if script:
            self.gcode.run_script(script)

    def _settle(self):
        """Wait for the moves to finish and the sensor pins to report."""
        self.toolhead.wait_moves()
        if self.sensor_settle_time:
            self.reactor.pause(self.reactor.monotonic()
                               + self.sensor_settle_time)

    def _has_sensors(self, tool):
        return self.toolhead_present is not None or tool in self.dock_present

    def _verify_docked(self, tool):
        if not self._has_sensors(tool):
            return
        self._settle()
        problems = []
        if self.toolhead_present:
            problems.append("the toolhead sensor still reports a hotend")
        if self.dock_present.get(tool) is False:
            problems.append("the T%d dock sensor reports empty" % (tool,))
        if problems:
            raise self._error(
                "T%d did not dock: %s. Check the tool by hand, then run"
                " DD_SET_ACTIVE_TOOL." % (tool, " and ".join(problems)))

    def _verify_attached(self, tool):
        if not self._has_sensors(tool):
            return
        self._settle()
        problems = []
        if self.toolhead_present is False:
            problems.append("the toolhead sensor reports no hotend")
        if self.dock_present.get(tool):
            problems.append("T%d is still in its dock" % (tool,))
        if problems:
            raise self._error(
                "T%d was not picked up: %s. Check the tool by hand, then run"
                " DD_SET_ACTIVE_TOOL." % (tool, " and ".join(problems)))

    def _check_sensors_agree(self):
        if self.detached:
            raise self._error(
                "T%d detached from the toolhead. Re-attach it by hand (it is"
                " detected automatically) or run DD_SET_ACTIVE_TOOL."
                % (self.state.active_tool,))
        res = self._sensor_tool()
        if res is None or (res[0] != 'unknown'
                           and res[1] == self.state.active_tool):
            return
        cur = self.state.active_tool
        seen = {'none': "no hotend on the toolhead",
                'unknown': "an unidentified hotend on the toolhead",
                'attached': "T%d on the toolhead" % (res[1],)}[res[0]]
        raise self._error(
            "sensors report %s but the active tool is %s. Fix it by hand or"
            " run DD_SET_ACTIVE_TOOL." % (seen, "T%d" % cur if cur >= 0
                                          else "none"))

    def _settings_status(self):
        settings = {key: getattr(self, key) for key in SETTINGS}
        for tool in range(self.tool_count):
            settings[DOCK_PIN % (tool,)] = self.dock_sensor_pins.get(tool)
            settings[DOCK_ENABLED % (tool,)] = self.dock_sensor_enabled.get(
                tool, True)
        return settings

    def _sensor_status(self):
        return {'toolhead': self.toolhead_present,
                'docks': {"T%d" % t: self.dock_present.get(t)
                          for t in range(self.tool_count)}}

    def _lookup_objects(self, module):
        lookup = getattr(self.printer, 'lookup_objects', None)
        if lookup is not None:
            return lookup(module)
        objects = getattr(self.printer, 'objects', {})
        return [(n, o) for n, o in sorted(objects.items())
                if n.startswith(module + " ")]

    def _sensor_list(self, eventtime):
        """Every sensor slot for the panel and DD_QUERY_SENSORS.

        configured: a pin is set (or the object exists); enabled: the
        sensor is read; detected: triggered (True), open (False), unknown
        (None, also for disabled or not configured sensors). setting is the
        DD_SET_CONFIG option that switches it; gcode a live command."""
        out = []
        pin = self.toolhead_sensor_pin
        on = bool(pin) and self.toolhead_sensor_enabled
        out.append({'id': 'toolhead', 'name': "Toolhead Sensor",
                    'kind': 'toolhead', 'pin': pin, 'configured': bool(pin),
                    'enabled': on, 'detected': self.toolhead_present
                    if on else None, 'setting': 'toolhead_sensor_enabled'})
        for tool in range(self.tool_count):
            pin = self.dock_sensor_pins.get(tool)
            flag = self.dock_sensor_enabled.get(tool, True)
            on = bool(pin) and self.dock_sensors_enabled and flag
            out.append({'id': 'dock_t%d' % (tool,), 'name': "Dock T%d" % (
                tool,), 'kind': 'dock', 'tool': tool, 'pin': pin,
                'configured': bool(pin), 'enabled': on,
                'detected': self.dock_present.get(tool) if on else None,
                'setting': DOCK_ENABLED % (tool,)})
        for module in ('filament_switch_sensor', 'filament_motion_sensor'):
            for name, obj in self._lookup_objects(module):
                short = name.split(None, 1)[-1]
                try:
                    s = obj.get_status(eventtime)
                except Exception:
                    s = {}
                out.append({'id': name, 'name': "Filament " + short,
                            'kind': 'filament', 'sensor': short, 'pin': None,
                            'configured': True,
                            'enabled': bool(s.get('enabled', True)),
                            'detected': s.get('filament_detected'),
                            'setting': None})
        probe = self.printer.lookup_object('probe', None)
        if probe is not None:
            try:
                s = probe.get_status(eventtime)
            except Exception:
                s = {}
            out.append({'id': 'probe', 'name': "Probe", 'kind': 'probe',
                        'pin': None, 'configured': True, 'enabled': True,
                        'detected': s.get('last_query'), 'setting': None})
        return out

    ##################################################################
    # Status
    ##################################################################

    def get_status(self, eventtime=None):
        if eventtime is None:
            eventtime = self.reactor.monotonic()
        w = self._wizard or {}
        docks = {}
        for tool, d in self.state.docks.items():
            docks["T%d" % tool] = {'x': d[0], 'y': d[1], 'z': d[2]}
        offsets = {}
        for tool in range(self.tool_count):
            if tool == 0 or tool in self.state.offsets:
                o = self.state.offset(tool)
                offsets["T%d" % tool] = {'x': o[0], 'y': o[1], 'z': o[2]}
        detected = self._sensor_tool()
        return {
            'version': VERSION,
            'tool_count': self.tool_count,
            'active_tool': self.state.active_tool,
            'tool_state': self._tool_state(),
            'detected_tool': None if detected is None else detected[1],
            'sensors': self._sensor_status(),
            'sensor_list': self._sensor_list(eventtime),
            'panel_layout': self.panel_layout,
            'pid_tuning': self.pid_tuning,
            'pid_result': self.pid_result,
            'dock_extra_y': self.dock_extra_y,
            'safe_y_effective': self._safe_y(),
            'auto_home_leveling_active': self._leveling() or 'none',
            'kinematics_type': self.kinematics_type,
            'probe_type': self.probe_type,
            'docks': docks,
            'offsets': offsets,
            'wizard': w.get('kind', ''),
            'wizard_step': w.get('step') or '',
            'wizard_tool': -1 if w.get('tool') is None else w['tool'],
            'jog_step': self.jog_step,
            'camera_url': self.camera_url,
            'camera_circle_px': self.camera_circle_px,
            'camera_flip_x': self.camera_flip_x,
            'camera_flip_y': self.camera_flip_y,
            'prompt': self._prompt_state,
            'paper_reference': self.state.paper_ref_z is not None,
            'restart_pending': self.restart_pending,
            'pending_settings': dict(self.pending_settings),
            'settings': self._settings_status(),
            'nest_file': self.nest.path,
            'shared_extruder': self.extruder_name,
            'tools': {"T%d" % t: self._tool_status(t, eventtime)
                      for t in range(self.tool_count)},
            'config_conflicts': list(self.config_conflicts),
        }

    ##################################################################
    # Helpers
    ##################################################################

    def _error(self, msg):
        return self.printer.command_error("Dragons Den: " + msg)

    def _respond(self, msg):
        self.gcode.respond_info("Dragons Den: " + msg)

    def _save(self):
        try:
            self.nest.save(self.state)
        except (IOError, OSError) as e:
            logging.exception("dragons_den: unable to write %s",
                              self.nest.path)
            raise self._error("unable to write %s: %s" % (self.nest.path, e))
        self._sync_tool_macros()

    def _run(self, script):
        self.gcode.run_script_from_command(script)

    def _check_tool(self, tool, allow_none=False):
        lo = -1 if allow_none else 0
        if tool < lo or tool >= self.tool_count:
            raise self._error("invalid tool %d (tool_count is %d)"
                              % (tool, self.tool_count))

    def _toolhead_status(self):
        return self.toolhead.get_status(self.reactor.monotonic())

    def _homed_axes(self):
        return self._toolhead_status()['homed_axes']

    def _require_homed(self, axes):
        homed = self._homed_axes()
        missing = [a for a in axes if a not in homed]
        if missing:
            raise self._error("home %s first (G28)"
                              % (''.join(missing).upper(),))

    def _leveling(self):
        """'z_tilt' / 'quad_gantry_level' / None for auto_home_leveling"""
        mode = self.auto_home_leveling
        if mode == 'auto':
            for name in ('z_tilt', 'quad_gantry_level'):
                if self.printer.lookup_object(name, None) is not None:
                    return name
            return None
        return None if mode == 'none' else mode

    def _ensure_homed(self, axes=AXES):
        """Home instead of refusing: G28, then Z_TILT_ADJUST or
        QUAD_GANTRY_LEVEL (auto_home_leveling) and G28 Z again, because
        leveling moves Z. Each step finishes before the next starts."""
        homed = self._homed_axes()
        if all(a in homed for a in axes):
            return False
        level = self._leveling()
        self._respond("not homed: G28%s" % (
            ", %s, G28 Z" % (LEVELING_GCODE[level],) if level else ""))
        self._run("G28")
        self.toolhead.wait_moves()
        if level:
            self._run(LEVELING_GCODE[level])
            self.toolhead.wait_moves()
            self._run("G28 Z")
            self.toolhead.wait_moves()
        missing = [a for a in axes if a not in self._homed_axes()]
        if missing:
            raise self._error("homing did not home %s"
                              % (''.join(missing).upper(),))
        return True

    def _reset_offsets(self):
        """G-code offset to 0,0,0 (no move): dock, undock and calibration
        moves happen with machine coordinates = G-code coordinates"""
        self._run("SET_GCODE_OFFSET X=0.000000 Y=0.000000 Z=0.000000 MOVE=0")
        self.toolhead.wait_moves()

    def _apply_tool_offsets(self, tool):
        """The attached hotend's offset_x/y/z as the G-code offset
        (absolute, no move); no hotend: 0,0,0"""
        if tool is None or tool < 0:
            self._reset_offsets()
            return
        self._run("SET_GCODE_OFFSET X=%.6f Y=%.6f Z=%.6f MOVE=0"
                  % tuple(self.state.offset(tool)))
        self.toolhead.wait_moves()

    def _bed_center(self):
        status = self._toolhead_status()
        mins, maxs = status['axis_minimum'], status['axis_maximum']
        return (mins[0] + maxs[0]) / 2., (mins[1] + maxs[1]) / 2.

    def _step(self, x=None, y=None, z=None, speed=None):
        """One move of a dock / pickup sequence, finished before the next
        (a move to where the toolhead already is is skipped)"""
        pos = self.toolhead.get_position()
        if all(v is None or v == pos[i] for i, v in enumerate((x, y, z))):
            return
        self._move(x=x, y=y, z=z, speed=speed)
        self.toolhead.wait_moves()

    def _lock_step(self, dist, tool):
        """Extruder lock (+) / unlock (-) move, finished before the next"""
        self._extruder_lock(dist, tool)
        self.toolhead.wait_moves()

    def _park_center(self, speed=None):
        x, y = self._bed_center()
        self._travel_xy(x, y, speed or self.travel_speed)

    def _safe_y_problem(self, safe_y, front_max, docks=None):
        """Why safe_y (None: unset) can't be used, or None. It must be
        inside the Y axis and behind the front dock zone and every dock."""
        if safe_y is None:
            return None
        status = self._toolhead_status()
        y_min = status['axis_minimum'][1]
        y_max = status['axis_maximum'][1]
        if not y_min <= safe_y <= y_max:
            return ("safe_y %s is outside the Y axis (%s to %s)"
                    % (_num(safe_y), _num(y_min), _num(y_max)))
        if front_max is not None and safe_y <= front_max:
            return ("safe_y %s must be behind the front dock zone:"
                    " greater than front_dock_max_y %s"
                    % (_num(safe_y), _num(front_max)))
        docks = self.state.docks if docks is None else docks
        for tool, dock in sorted(docks.items()):
            if safe_y <= dock[1]:
                return ("safe_y %s must be behind the T%d dock (Y=%s)"
                        % (_num(safe_y), tool, _num(dock[1])))
        return None

    def _safe_y(self):
        """safe_y, or (unset) the deepest dock's Y + clear_y_dist, capped
        at the end of the Y axis"""
        if self.safe_y is not None:
            return self.safe_y
        y_max = self._toolhead_status()['axis_maximum'][1]
        ys = [d[1] for d in self.state.docks.values()]
        if not ys:
            return y_max
        return min(max(ys) + self.clear_y_dist, y_max)

    def _safe_y_gate(self, speed=None):
        """First move of every drop-off and pick-up: Y only, to safe_y,
        finished before anything moves in X or Z"""
        self._move(y=self._safe_y(), speed=speed or self.travel_speed)
        self.toolhead.wait_moves()

    def _travel_xy(self, x, y, speed):
        """XY travel that never moves X in front of safe_y: up to safe_y
        first if needed, X there, then Y last if the target is in front"""
        safe = self._safe_y()
        if self.toolhead.get_position()[1] < safe:
            self._step(y=safe, speed=speed)
        if y >= safe:
            self._step(x=x, y=y, speed=speed)
        else:
            self._step(x=x, speed=speed)
            self._step(y=y, speed=speed)

    def _require_dock(self, tool):
        if tool not in self.state.docks:
            raise self._error("dock for T%d is not calibrated"
                              " (run DD_CALIBRATE_DOCKS)" % (tool,))
        self._check_front_dock(tool, self.state.docks[tool][1])
        self._check_seat_y(tool, self.state.docks[tool][1])
        safe = self._safe_y()
        if self.state.docks[tool][1] >= safe:
            raise self._error(
                "T%d dock Y=%.3f is not in front of safe_y %s: set safe_y"
                " behind the docks" % (tool, self.state.docks[tool][1],
                                       _num(safe)))
        pre = self.state.docks[tool][1] + self.undock_pre_entry_offset
        if pre >= safe:
            raise self._error(
                "T%d undock stop Y=%.3f (dock_y + undock_pre_entry_offset)"
                " is not in front of safe_y %s: lower undock_pre_entry_offset"
                " or raise safe_y" % (tool, pre, _num(safe)))

    def _seat_y(self, dock_y):
        """Where the bolts sit fully in the dock: dock_extra_y past the
        entry point, toward the front (-Y)."""
        return dock_y - self.dock_extra_y

    def _check_seat_y(self, tool, dock_y):
        if not self.dock_extra_y:
            return
        y_min = self._toolhead_status()['axis_minimum'][1]
        seat = self._seat_y(dock_y)
        if seat < y_min:
            raise self._error(
                "T%d dock Y=%.3f minus dock_extra_y %s is %.3f, beyond the Y"
                " minimum %.3f. Lower dock_extra_y or recalibrate the dock."
                % (tool, dock_y, _num(self.dock_extra_y), seat, y_min))

    def _front_dock_limit(self):
        """(limit, inclusive): dock Y must be <= front_dock_max_y when set,
        otherwise strictly in the front half of the Y axis."""
        if self.front_dock_max_y is not None:
            return self.front_dock_max_y, True
        status = self._toolhead_status()
        y_min = status['axis_minimum'][1]
        y_max = status['axis_maximum'][1]
        return (y_min + y_max) / 2., False

    def _check_front_dock(self, tool, dock_y):
        """Docks live on a front-mounted dock bar: reject rear positions."""
        limit, inclusive = self._front_dock_limit()
        if dock_y <= limit if inclusive else dock_y < limit:
            return
        raise self._error(
            "T%d dock Y=%.3f is not on the front dock bar (must be %s %.3f)."
            " Docks must be front-mounted at low Y; recalibrate with"
            " DD_CALIBRATE_DOCKS%s." % (
                tool, dock_y, "<=" if inclusive else "<", limit,
                "" if inclusive else " or set front_dock_max_y"))

    def _max_z(self):
        return self._toolhead_status()['axis_maximum'][2]

    def _move(self, x=None, y=None, z=None, speed=None):
        self.toolhead.manual_move([x, y, z], speed or self.travel_speed)

    def _set_kinematic_position(self, pos, axes):
        """Set the toolhead position and mark `axes` as homed.

        Newer Klipper takes homing_axes as a string ("xy"), older releases
        as a tuple of axis indexes. A string passed to the old API raises
        TypeError while indexing the rails, so try the new form first.
        """
        try:
            self.toolhead.set_position(pos, homing_axes=axes)
        except TypeError:
            self.toolhead.set_position(
                pos, homing_axes=tuple(AXES.index(a) for a in axes))

    def _ensure_kinematic(self, axes):
        """Allow motion on unhomed axes by assuming the toolhead is at the
        middle of each unhomed axis. Only used inside wizards, where the true
        position is measured afterwards by homing. Returns True if any axis
        was assumed."""
        homed = self._homed_axes()
        missing = [a for a in axes if a not in homed]
        if not missing:
            return False
        status = self._toolhead_status()
        mins, maxs = status['axis_minimum'], status['axis_maximum']
        pos = self.toolhead.get_position()
        for a in missing:
            i = AXES.index(a)
            pos[i] = (mins[i] + maxs[i]) / 2.
        self._set_kinematic_position(pos, axes)
        if self._wizard is not None:
            self._wizard['assumed'] = True
        return True

    def _locate_by_homing(self, pre_move, home_axes):
        """Measure where the toolhead is right now in machine coordinates.

        Records every kinematic stepper's MCU step count, runs pre_move and
        the homing sequence, then walks the counted steps back from the
        homed position. MCU step counts are not reset by homing or
        SET_KINEMATIC_POSITION, so this works from an unhomed start and for
        any kinematics (cartesian, corexy, ...)."""
        th = self.toolhead
        th.wait_moves()
        kin = th.get_kinematics()
        steppers = kin.get_steppers()
        before = {s.get_name(): s.get_mcu_position() for s in steppers}
        if pre_move is not None:
            pre_move()
        for axis in home_axes:
            self._run("G28 %s" % (axis.upper(),))
        th.wait_moves()
        stepper_pos = {}
        for s in steppers:
            moved = (s.get_mcu_position() - before[s.get_name()]) \
                * s.get_step_dist()
            stepper_pos[s.get_name()] = s.get_commanded_position() - moved
        pos = kin.calc_position(stepper_pos)
        if self._wizard is not None:
            self._wizard['assumed'] = False
        return [pos[0], pos[1], pos[2]]

    def _lift(self, dist):
        pos = self.toolhead.get_position()
        self._step(z=min(pos[2] + dist, self._max_z()), speed=self.z_speed)

    def _safe_travel(self, x, y, z):
        """Travel to x, y, z: rise first, move XY, then descend."""
        pos = self.toolhead.get_position()
        high = min(max(pos[2], z), self._max_z())
        if high > pos[2]:
            self._move(z=high, speed=self.z_speed)
        self._move(x=x, y=y)
        if z != high:
            self._move(z=z, speed=self.z_speed)

    def _extruder_lock(self, dist, tool=None):
        """Run the shared extruder to lock (+) or unlock (-) the hotend of
        `tool`. The move is on the shared extruder; the temperature check
        is against that hotend's own heater."""
        if not dist:
            return
        extruder = self.printer.lookup_object(self.extruder_name, None)
        if extruder is None:
            raise self._error("extruder '%s' not found" % (self.extruder_name,))
        self._ensure_shared_extruder()
        heater = self._gate_heater(tool) or extruder.get_heater()
        if heater.can_extrude:
            self._lock_tool = tool
            try:
                e = self.toolhead.get_position()[3]
                self.toolhead.manual_move([None, None, None, e + dist],
                                          self.lock_speed)
            finally:
                self._lock_tool = None
            return
        try:
            self._run("FORCE_MOVE STEPPER=%s DISTANCE=%.4f VELOCITY=%.3f"
                      % (self.extruder_name, dist, self.lock_speed))
        except self.printer.command_error as e:
            raise self._error(
                "extruder is below min_extrude_temp and FORCE_MOVE failed"
                " (%s). Heat the hotend or set enable_force_move: True in"
                " [force_move]." % (e,))

    ##################################################################
    # Shared extruder, per-hotend heaters and tuning
    ##################################################################

    def _ensure_shared_extruder(self, run=None):
        """Every hotend feeds from the one toolhead extruder: never switch
        to another motion queue, and switch back if something else did."""
        get = getattr(self.toolhead, 'get_extruder', None)
        if get is None:
            return
        cur = get()
        name = cur.get_name() if hasattr(cur, 'get_name') else None
        if name != self.extruder_name:
            (run or self._run)("ACTIVATE_EXTRUDER EXTRUDER=%s"
                               % (self.extruder_name,))

    def _default_heater(self, tool, heaters):
        """T0: the shared [extruder]'s heater. Tn: the heater-only
        [extruder<n>] section, else [heater_generic hotend_t<n>], else the
        shared extruder's heater (one heater wired through the toolhead)."""
        if tool > 0:
            for name in ("extruder%d" % (tool,), "hotend_t%d" % (tool,)):
                if name in heaters and name != self.extruder_name:
                    return name
        return self.extruder_name

    def _heater_problem(self, tool, name):
        heaters = self.pheaters.get_all_heaters()
        if name not in heaters:
            return ("T%d heater '%s' not found (known: %s)"
                    % (tool, name, ", ".join(sorted(heaters))))
        obj = self.printer.lookup_object(name, None)
        if (name != self.extruder_name and obj is not None
                and getattr(obj, 'extruder_stepper', None) is not None):
            # [extruderN] used as a hotend heater must be heater-only:
            # the stepper belongs to the shared extruder
            return ("T%d heater [%s] has its own stepper. Hotend heaters"
                    " must be heater-only sections (no step_pin, dir_pin,"
                    " enable_pin): filament motion uses [%s]."
                    % (tool, name, self.extruder_name))
        return None

    def _fan_object(self, name):
        if not name:
            return None
        return (self.printer.lookup_object("heater_fan " + name, None)
                or self.printer.lookup_object(name, None))

    def _default_fan(self, tool):
        name = "hotend_fan%s" % ("%d" % (tool,) if tool else "",)
        return name if self._fan_object(name) is not None else None

    def _fan_problem(self, tool, fan, heater):
        if fan is None:
            return None
        obj = self._fan_object(fan)
        if obj is None:
            return "T%d heater_fan '%s' not found" % (tool, fan)
        watched = getattr(obj, 'heater_names', None)
        if watched is not None and heater not in watched:
            return ("T%d [heater_fan %s] watches %s, but T%d's heater is %s"
                    % (tool, fan, ", ".join(watched), tool, heater))
        return None

    def _gate_heater(self, tool=None):
        """Heater whose min_extrude_temp guards extrusion: the hotend on
        the toolhead (or the one being locked)."""
        if tool is None:
            tool = self._lock_tool
        if tool is None:
            tool = self.state.active_tool
        name = self._heater_name(tool)
        if name is None:
            return None
        try:
            return self.pheaters.lookup_heater(name)
        except Exception:
            return None

    def _install_extrude_gate(self, extruder):
        """Extrusion runs on the shared extruder, but the hotend on the
        toolhead has its own heater. Klipper's check_move tests the
        extruder's own heater (T0's) against min_extrude_temp; point it at
        the active hotend's heater for the duration of the check."""
        orig = getattr(extruder, 'check_move', None)
        own = getattr(extruder, 'heater', None)
        if orig is None or own is None:
            logging.warning("dragons_den: cannot route min_extrude_temp"
                            " checks to the active hotend's heater")
            return

        def check_move(*args, **kwargs):
            heater = self._gate_heater()
            if heater is None or heater is own:
                return orig(*args, **kwargs)
            extruder.heater = heater
            try:
                return orig(*args, **kwargs)
            finally:
                extruder.heater = own
        extruder.check_move = check_move

    def _tool_status(self, tool, eventtime):
        params = self._tool_params(tool)
        out = params.status()
        try:
            hs = self.pheaters.lookup_heater(params.heater).get_status(
                eventtime)
        except Exception:
            hs = {}
        out['temperature'] = hs.get('temperature')
        out['target'] = hs.get('target')
        out['power'] = hs.get('power')
        fan = self._fan_object(params.fan)
        out['fan_speed'] = (fan.get_status(eventtime).get('speed')
                            if fan is not None else None)
        out['hardware'] = self._hardware_status(tool, params)
        dock = self.state.docks.get(tool)
        out['dock'] = None if dock is None else {
            'x': dock[0], 'y': dock[1], 'z': dock[2]}
        out['offset'] = dict(zip(AXES, self.state.offset(tool)))
        out['dock_sensor_pin'] = self.dock_sensor_pins.get(tool)
        return out

    def _tool_params(self, tool):
        if tool is None or tool < 0:
            return None
        return self.tools.get(tool) or ToolParams(
            tool, self.extruder_name, self.extruder_name)

    def _heater_name(self, tool):
        params = self._tool_params(tool)
        return None if params is None else params.heater

    def _heater_target(self, name):
        heater = self.pheaters.lookup_heater(name)
        return heater.get_status(self.reactor.monotonic()).get('target', 0.)

    def _set_heater(self, name, temp, wait=False):
        heater = self.pheaters.lookup_heater(name)
        self.pheaters.set_temperature(heater, temp, False)
        if wait and temp > 0. and self.wait_for_temp:
            # TEMPERATURE_WAIT-style: done once within temp_tolerance
            self._run('TEMPERATURE_WAIT SENSOR="%s" MINIMUM=%.1f'
                      % (self._sensor_name(name),
                         max(0., temp - self.temp_tolerance)))

    def _sensor_name(self, heater):
        if heater == self.extruder_name or self.printer.lookup_object(
                heater, None) is not None:
            return heater
        return "heater_generic %s" % (heater,)

    def _apply_tool_tuning(self, tool, run=None):
        """Pressure advance and retraction of the hotend on the toolhead,
        always applied to the shared extruder."""
        params = self._tool_params(tool)
        if params is None:
            return
        run = run or self._run
        self._ensure_shared_extruder(run)
        base = self._base_tuning
        pa = params.pressure_advance
        st = params.smooth_time
        if pa is None:
            pa = base.get('pressure_advance')
        if st is None:
            st = base.get('smooth_time')
        if pa is not None:
            run("SET_PRESSURE_ADVANCE EXTRUDER=%s ADVANCE=%.6f"
                " SMOOTH_TIME=%.6f" % (self.extruder_name, pa, st or 0.))
        if self.printer.lookup_object('firmware_retraction', None) is None:
            return
        args = []
        for key in RETRACT_KEYS:
            value = getattr(params, key)
            if value is None:
                value = base.get(key)
            if value is not None:
                args.append("%s=%.4f" % (key.upper(), value))
        if args:
            run("SET_RETRACTION " + " ".join(args))

    def _make_temp_cmd(self, name, wait):
        orig = self._orig_temp_cmds[name]

        def cmd(gcmd):
            tool = gcmd.get_int('T', None)
            if tool is None:
                tool = self.state.active_tool
            heater = self._heater_name(tool) if 0 <= tool < self.tool_count \
                else None
            if heater is None or heater == self.extruder_name:
                orig(gcmd)
                return
            temp = gcmd.get_float('S', 0.)
            self.pheaters.set_temperature(
                self.pheaters.lookup_heater(heater), temp, wait)
        return cmd

    def _heater_handoff_start(self, current, target):
        """Carry the print temperature from the outgoing hotend to the
        incoming one when they have different heaters. Heats the target
        while it is still docked. Returns the temperature to wait for."""
        old_h = self._heater_name(current)
        new_h = self._heater_name(target)
        if old_h is None or new_h is None or old_h == new_h:
            return None
        temp = self._heater_target(old_h)
        if temp > 0.:
            self._set_heater(new_h, temp)
            return temp
        return None

    def _heater_handoff_docked(self, current, target):
        old_h = self._heater_name(current)
        if old_h is None or old_h == self._heater_name(target):
            return
        self._set_heater(old_h, self._tool_params(current).standby_temp)

    def _heater_section(self, heater):
        """Config section of a heater: [extruder] / [extruderN] or
        [heater_generic <name>]."""
        if heater == self.extruder_name or re.match(r"^extruder\d*$", heater):
            return heater
        obj = self.printer.lookup_object(heater, None)
        if obj is not None and hasattr(obj, 'get_heater'):
            return heater
        return "heater_generic %s" % (heater,)

    @staticmethod
    def _default_fan_name(tool):
        return "hotend_fan%s" % ("%d" % (tool,) if tool else "",)

    def _parse_params(self, gcmd, table):
        out = {}
        for param, option, spec in table:
            raw = gcmd.get(param, None)
            if raw is None:
                continue
            try:
                out[option] = _parse_setting(option, raw.strip(), spec)
            except ValueError as e:
                raise gcmd.error("Dragons Den: %s" % (e,))
        return out

    def cmd_DD_SET_HOTEND(self, gcmd):
        """Change a hotend's settings and save them to its sections in
        dragons-den/dragonsnest.cfg:
          [dd_tool Tn]           HEATER, FAN, DOCK_SENSOR_PIN, pressure
                                 advance, retraction, standby temperature
          heater ([extruderN])   HEATER_PIN, SENSOR_TYPE, SENSOR_PIN, PID_KP..
          [heater_fan <fan>]     FAN_PIN, FAN_MAX_POWER, FAN_HEATER_TEMP
        Tuning applies at once; hardware needs a Klipper restart."""
        tool = gcmd.get_int('TOOL', minval=0)
        self._check_tool(tool)
        params = self.tools.setdefault(tool, ToolParams(
            tool, self.extruder_name, self.extruder_name))
        heaters = set(self.pheaters.get_all_heaters())
        tool_text, restart = {}, []
        heater_hw = self._parse_params(gcmd, HEATER_HW)
        fan_hw = self._parse_params(gcmd, FAN_HW)
        heater = gcmd.get('HEATER', None)
        new_heater = False
        if heater is not None:
            heater = heater.strip()
            if heater not in heaters and re.match(r"^extruder\d+$", heater) \
                    and heater_hw:
                new_heater = True       # created by this command
                restart.append("heater %s" % (heater,))
            else:
                err = self._heater_problem(tool, heater)
                if err:
                    raise gcmd.error("Dragons Den: " + err)
            tool_text['heater'] = heater
        target_heater = heater or params.heater
        fan = gcmd.get('FAN', None)
        if fan is not None:
            fan = fan.strip()
            if fan.lower() in ('', 'none'):
                fan = None
        elif fan_hw and params.fan is None:
            fan = self._default_fan_name(tool)
        new_fan = (fan is not None and fan_hw
                   and self._fan_object(fan) is None)
        if fan is not None or gcmd.get('FAN', None) is not None:
            if not new_fan and not new_heater:
                err = self._fan_problem(tool, fan, target_heater)
                if err:
                    raise gcmd.error("Dragons Den: " + err)
            tool_text['fan'] = fan
        elif heater is not None and not new_heater:
            err = self._fan_problem(tool, params.fan, heater)
            if err:
                raise gcmd.error("Dragons Den: %s (change FAN= too)" % (err,))
        target_fan = fan if 'fan' in tool_text else params.fan
        floats = {}
        for param, attr, option in TOOL_FLOATS:
            raw = gcmd.get(param, None)
            if raw is None:
                continue
            if raw.strip().lower() in ('', 'none'):
                floats[attr] = (option, None)
                continue
            try:
                value = float(raw)
            except ValueError:
                raise gcmd.error("Dragons Den: %s must be a number" % (param,))
            if value < 0.:
                raise gcmd.error("Dragons Den: %s must be >= 0" % (param,))
            floats[attr] = (option, value)
        color = gcmd.get('COLOR', None)
        color_given = color is not None
        if color_given:
            try:
                color = _parse_color(color)
            except ValueError as e:
                raise gcmd.error("Dragons Den: %s" % (e,))
            tool_text['color'] = _format_color(color)
        pin = gcmd.get('DOCK_SENSOR_PIN', None)
        if pin is not None:
            try:
                pin = _parse_setting('dock_sensor_pin', pin.strip(), PIN_SPEC)
            except ValueError as e:
                raise gcmd.error("Dragons Den: %s" % (e,))
            tool_text['dock_sensor_pin'] = pin
            restart.append("dock sensor pin")
        for attr, (option, value) in floats.items():
            tool_text[option] = None if value is None else _format_setting(
                value)
        if not (tool_text or heater_hw or fan_hw):
            raise gcmd.error("Dragons Den: no hotend settings given")
        sections = {}
        tsec = params.section if tool in self.tool_sections \
            else self.nest.tool_section(tool)
        if tool_text:
            if ("[%s]" % tsec) not in self._file_headers():
                tool_text = dict([('tool_number', str(tool))]
                                 + list(tool_text.items()))
            sections[tsec] = tool_text
        if heater_hw:
            hsec = self._heater_section(target_heater)
            if target_heater not in heaters:
                # A new heater-only [extruderN]: Klipper needs these too
                missing = [k for k in ('heater_pin', 'sensor_type',
                                       'sensor_pin') if k not in heater_hw]
                if missing:
                    raise gcmd.error(
                        "Dragons Den: new heater [%s] needs %s" % (
                            hsec, ", ".join(m.upper() for m in missing)))
                for k, v in NEW_HEATER_DEFAULTS:
                    heater_hw.setdefault(k, v)
            sections[hsec] = {k: _format_setting(v)
                              for k, v in heater_hw.items()}
            restart.append("[%s]" % (hsec,))
        if fan_hw:
            if target_fan is None:
                target_fan = self._default_fan_name(tool)
                tool_text['fan'] = target_fan
                sections.setdefault(tsec, tool_text)
            fsec = "heater_fan %s" % (target_fan,)
            if self._fan_object(target_fan) is None:
                if 'pin' not in fan_hw:
                    raise gcmd.error("Dragons Den: new [%s] needs FAN_PIN"
                                     % (fsec,))
                fan_hw.setdefault('heater', target_heater)
                fan_hw.setdefault('heater_temp', 50.)
            sections[fsec] = {k: _format_setting(v) for k, v in fan_hw.items()}
            restart.append("[%s]" % (fsec,))
        try:
            self.nest.update_sections(sections)
        except (IOError, OSError) as e:
            raise self._error("unable to write %s: %s" % (self.nest.path, e))
        self._reload_file_sections()
        # Live changes
        for attr, (option, value) in floats.items():
            setattr(params, attr, value if value is not None or
                    attr != 'standby_temp' else 0.)
        if heater is not None and not new_heater:
            params.heater = heater
        if 'fan' in tool_text and (tool_text['fan'] is None
                                   or self._fan_object(tool_text['fan'])):
            params.fan = tool_text['fan']
        if floats and tool == self.state.active_tool:
            self._apply_tool_tuning(tool)
        if color_given:
            params.color = color
            self._sync_tool_macros()
        msg = "T%d %s, saved to %s" % (tool, params.describe(),
                                       self.nest.path)
        if restart:
            self.restart_pending = True
            msg += ". RESTART Klipper to apply %s" % (", ".join(restart),)
        self._respond(msg)

    def _file_headers(self):
        return set("[%s]" % (sec,) for sec in self._file_sections)

    def _reload_file_sections(self):
        try:
            self._file_sections = self.nest.read_sections()
        except NestError as e:
            logging.warning("dragons_den: %s", e)
            self._file_sections = {}

    def cmd_DD_PID_CALIBRATE(self, gcmd):
        """Older form of DD_PID_TUNE: TOOL (default: active) TARGET=t"""
        tool = gcmd.get_int('TOOL', self.state.active_tool, minval=0)
        self._pid_tune(tool, gcmd.get_float('TARGET', above=0.), True)

    def cmd_DD_PID_TUNE(self, gcmd):
        """DD_PID_TUNE TOOL=n [TEMP=200] [SAVE=1]: PID_CALIBRATE that
        hotend's own heater; SAVE=1 writes control/pid_Kp/Ki/Kd into its
        heater section of dragonsnest.cfg, SAVE=0 only reports them (and
        leaves them for SAVE_CONFIG)."""
        tool = gcmd.get_int('TOOL', minval=0)
        temp = gcmd.get_float('TEMP', gcmd.get_float('TARGET', 200.),
                              above=0.)
        self._pid_tune(tool, temp, bool(gcmd.get_int('SAVE', 1)))

    def _pid_tune(self, tool, target, save):
        """PID_CALIBRATE the hotend's own heater (its [heater_fan] runs by
        itself above heater_temp) and take the result from configfile's
        pending SAVE_CONFIG items."""
        self._check_tool(tool)
        heater = self._heater_name(tool)
        section = self._heater_section(heater)
        self.pid_tuning = {'tool': tool, 'heater': heater,
                           'target': target}
        try:
            self._run("PID_CALIBRATE HEATER=%s TARGET=%.1f"
                      % (heater, target))
        finally:
            self.pid_tuning = None
        configfile = self.printer.lookup_object('configfile')
        pending = configfile.get_status(self.reactor.monotonic()).get(
            'save_config_pending_items', {})
        found = {k.lower(): v for k, v in pending.get(section, {}).items()}
        if 'pid_kp' not in found:
            raise self._error("PID_CALIBRATE gave no result for [%s]"
                              % (section,))
        values = {'control': found.get('control', 'pid')}
        for key in ('pid_Kp', 'pid_Ki', 'pid_Kd'):
            values[key] = found[key.lower()]
        self.pid_result = dict(values, tool=tool, section=section,
                               target=target, saved=save)
        if not save:
            self._respond("T%d PID for [%s]: Kp=%s Ki=%s Kd=%s (not saved:"
                          " DD_PID_TUNE SAVE=1, or the Save PID button)"
                          % (tool, section, values['pid_Kp'],
                             values['pid_Ki'], values['pid_Kd']))
            return
        self.nest.update_settings(section, values)
        self._reload_file_sections()
        remove = getattr(configfile, 'remove_section', None)
        if remove is not None:
            remove(section)
        self.restart_pending = True
        self._respond("T%d PID saved to [%s] in %s: Kp=%s Ki=%s Kd=%s."
                      " RESTART Klipper (or FIRMWARE_RESTART) to apply." % (
                          tool, section, self.nest.path, values['pid_Kp'],
                          values['pid_Ki'], values['pid_Kd']))

    def cmd_DD_SET_TEMP(self, gcmd):
        """DD_SET_TEMP TOOL=n TEMP=t [WAIT=1]: the target of that hotend's
        own heater only; every other hotend keeps its target."""
        tool = gcmd.get_int('TOOL', minval=0)
        self._check_tool(tool)
        temp = gcmd.get_float('TEMP', gcmd.get_float('TARGET', None),
                              minval=0.)
        if temp is None:
            raise gcmd.error("Dragons Den: DD_SET_TEMP needs TEMP=")
        name = self._heater_name(tool)
        heater = self.pheaters.lookup_heater(name)
        try:
            self.pheaters.set_temperature(heater, temp, False)
        except self.printer.command_error as e:
            raise gcmd.error("Dragons Den: T%d [%s]: %s" % (tool, name, e))
        if gcmd.get_int('WAIT', 0) and temp > 0.:
            self._run('TEMPERATURE_WAIT SENSOR="%s" MINIMUM=%.1f'
                      % (self._sensor_name(name),
                         max(0., temp - self.temp_tolerance)))
        self._respond("T%d [%s] target %s" % (
            tool, name, "off" if not temp else "%s C" % (_num(temp),)))

    def _make_temp_cmd(self, name, wait):
        orig = self._orig_temp_cmds[name]

        def cmd(gcmd):
            tool = gcmd.get_int('T', None)
            if tool is None:
                tool = self.state.active_tool
            heater = self._heater_name(tool) if 0 <= tool < self.tool_count \
                else None
            if heater is None or heater == self.extruder_name:
                orig(gcmd)
                return
            temp = gcmd.get_float('S', 0.)
            self.pheaters.set_temperature(
                self.pheaters.lookup_heater(heater), temp, wait)
        return cmd

    def _heater_handoff_start(self, current, target):
        """Carry the print temperature from the outgoing hotend to the
        incoming one when they have different heaters. Heats the target
        while it is still docked. Returns the temperature to wait for."""
        old_h = self._heater_name(current)
        new_h = self._heater_name(target)
        if old_h is None or new_h is None or old_h == new_h:
            return None
        temp = self._heater_target(old_h)
        if temp > 0.:
            self._set_heater(new_h, temp)
            return temp
        return None

    def _heater_handoff_docked(self, current, target):
        old_h = self._heater_name(current)
        if old_h is None or old_h == self._heater_name(target):
            return
        self._set_heater(old_h, self._tool_params(current).standby_temp)

    def _heater_section(self, heater):
        """Config section of a heater: [extruder] / [extruderN] or
        [heater_generic <name>]."""
        if heater == self.extruder_name or re.match(r"^extruder\d*$", heater):
            return heater
        obj = self.printer.lookup_object(heater, None)
        if obj is not None and hasattr(obj, 'get_heater'):
            return heater
        return "heater_generic %s" % (heater,)

    @staticmethod
    def _default_fan_name(tool):
        return "hotend_fan%s" % ("%d" % (tool,) if tool else "",)

    def _parse_params(self, gcmd, table):
        out = {}
        for param, option, spec in table:
            raw = gcmd.get(param, None)
            if raw is None:
                continue
            try:
                out[option] = _parse_setting(option, raw.strip(), spec)
            except ValueError as e:
                raise gcmd.error("Dragons Den: %s" % (e,))
        return out

    def cmd_DD_SET_HOTEND(self, gcmd):
        """Change a hotend's settings and save them to its sections in
        dragons-den/dragonsnest.cfg:
          [dd_tool Tn]           HEATER, FAN, DOCK_SENSOR_PIN, pressure
                                 advance, retraction, standby temperature
          heater ([extruderN])   HEATER_PIN, SENSOR_TYPE, SENSOR_PIN, PID_KP..
          [heater_fan <fan>]     FAN_PIN, FAN_MAX_POWER, FAN_HEATER_TEMP
        Tuning applies at once; hardware needs a Klipper restart."""
        tool = gcmd.get_int('TOOL', minval=0)
        self._check_tool(tool)
        params = self.tools.setdefault(tool, ToolParams(
            tool, self.extruder_name, self.extruder_name))
        heaters = set(self.pheaters.get_all_heaters())
        tool_text, restart = {}, []
        heater_hw = self._parse_params(gcmd, HEATER_HW)
        fan_hw = self._parse_params(gcmd, FAN_HW)
        heater = gcmd.get('HEATER', None)
        new_heater = False
        if heater is not None:
            heater = heater.strip()
            if heater not in heaters and re.match(r"^extruder\d+$", heater) \
                    and heater_hw:
                new_heater = True       # created by this command
                restart.append("heater %s" % (heater,))
            else:
                err = self._heater_problem(tool, heater)
                if err:
                    raise gcmd.error("Dragons Den: " + err)
            tool_text['heater'] = heater
        target_heater = heater or params.heater
        fan = gcmd.get('FAN', None)
        if fan is not None:
            fan = fan.strip()
            if fan.lower() in ('', 'none'):
                fan = None
        elif fan_hw and params.fan is None:
            fan = self._default_fan_name(tool)
        new_fan = (fan is not None and fan_hw
                   and self._fan_object(fan) is None)
        if fan is not None or gcmd.get('FAN', None) is not None:
            if not new_fan and not new_heater:
                err = self._fan_problem(tool, fan, target_heater)
                if err:
                    raise gcmd.error("Dragons Den: " + err)
            tool_text['fan'] = fan
        elif heater is not None and not new_heater:
            err = self._fan_problem(tool, params.fan, heater)
            if err:
                raise gcmd.error("Dragons Den: %s (change FAN= too)" % (err,))
        target_fan = fan if 'fan' in tool_text else params.fan
        floats = {}
        for param, attr, option in TOOL_FLOATS:
            raw = gcmd.get(param, None)
            if raw is None:
                continue
            if raw.strip().lower() in ('', 'none'):
                floats[attr] = (option, None)
                continue
            try:
                value = float(raw)
            except ValueError:
                raise gcmd.error("Dragons Den: %s must be a number" % (param,))
            if value < 0.:
                raise gcmd.error("Dragons Den: %s must be >= 0" % (param,))
            floats[attr] = (option, value)
        color = gcmd.get('COLOR', None)
        color_given = color is not None
        if color_given:
            try:
                color = _parse_color(color)
            except ValueError as e:
                raise gcmd.error("Dragons Den: %s" % (e,))
            tool_text['color'] = _format_color(color)
        pin = gcmd.get('DOCK_SENSOR_PIN', None)
        if pin is not None:
            try:
                pin = _parse_setting('dock_sensor_pin', pin.strip(), PIN_SPEC)
            except ValueError as e:
                raise gcmd.error("Dragons Den: %s" % (e,))
            tool_text['dock_sensor_pin'] = pin
            restart.append("dock sensor pin")
        for attr, (option, value) in floats.items():
            tool_text[option] = None if value is None else _format_setting(
                value)
        if not (tool_text or heater_hw or fan_hw):
            raise gcmd.error("Dragons Den: no hotend settings given")
        sections = {}
        tsec = params.section if tool in self.tool_sections \
            else self.nest.tool_section(tool)
        if tool_text:
            if ("[%s]" % tsec) not in self._file_headers():
                tool_text = dict([('tool_number', str(tool))]
                                 + list(tool_text.items()))
            sections[tsec] = tool_text
        if heater_hw:
            hsec = self._heater_section(target_heater)
            if target_heater not in heaters:
                # A new heater-only [extruderN]: Klipper needs these too
                missing = [k for k in ('heater_pin', 'sensor_type',
                                       'sensor_pin') if k not in heater_hw]
                if missing:
                    raise gcmd.error(
                        "Dragons Den: new heater [%s] needs %s" % (
                            hsec, ", ".join(m.upper() for m in missing)))
                for k, v in NEW_HEATER_DEFAULTS:
                    heater_hw.setdefault(k, v)
            sections[hsec] = {k: _format_setting(v)
                              for k, v in heater_hw.items()}
            restart.append("[%s]" % (hsec,))
        if fan_hw:
            if target_fan is None:
                target_fan = self._default_fan_name(tool)
                tool_text['fan'] = target_fan
                sections.setdefault(tsec, tool_text)
            fsec = "heater_fan %s" % (target_fan,)
            if self._fan_object(target_fan) is None:
                if 'pin' not in fan_hw:
                    raise gcmd.error("Dragons Den: new [%s] needs FAN_PIN"
                                     % (fsec,))
                fan_hw.setdefault('heater', target_heater)
                fan_hw.setdefault('heater_temp', 50.)
            sections[fsec] = {k: _format_setting(v) for k, v in fan_hw.items()}
            restart.append("[%s]" % (fsec,))
        try:
            self.nest.update_sections(sections)
        except (IOError, OSError) as e:
            raise self._error("unable to write %s: %s" % (self.nest.path, e))
        self._reload_file_sections()
        # Live changes
        for attr, (option, value) in floats.items():
            setattr(params, attr, value if value is not None or
                    attr != 'standby_temp' else 0.)
        if heater is not None and not new_heater:
            params.heater = heater
        if 'fan' in tool_text and (tool_text['fan'] is None
                                   or self._fan_object(tool_text['fan'])):
            params.fan = tool_text['fan']
        if floats and tool == self.state.active_tool:
            self._apply_tool_tuning(tool)
        if color_given:
            params.color = color
            self._sync_tool_macros()
        msg = "T%d %s, saved to %s" % (tool, params.describe(),
                                       self.nest.path)
        if restart:
            self.restart_pending = True
            msg += ". RESTART Klipper to apply %s" % (", ".join(restart),)
        self._respond(msg)

    def _file_headers(self):
        return set("[%s]" % (sec,) for sec in self._file_sections)

    def _reload_file_sections(self):
        try:
            self._file_sections = self.nest.read_sections()
        except NestError as e:
            logging.warning("dragons_den: %s", e)
            self._file_sections = {}

    def cmd_DD_PID_CALIBRATE(self, gcmd):
        """PID_CALIBRATE the hotend's own heater and store the result in
        its heater section of dragons-den/dragonsnest.cfg (instead of the
        SAVE_CONFIG block of printer.cfg, which would override it)."""
        tool = gcmd.get_int('TOOL', self.state.active_tool, minval=0)
        self._check_tool(tool)
        target = gcmd.get_float('TARGET', above=0.)
        heater = self._heater_name(tool)
        self._run("PID_CALIBRATE HEATER=%s TARGET=%.1f"
                  % (heater, target))
        section = self._heater_section(heater)
        configfile = self.printer.lookup_object('configfile')
        pending = configfile.get_status(self.reactor.monotonic()).get(
            'save_config_pending_items', {})
        found = {k.lower(): v for k, v in pending.get(section, {}).items()}
        if 'pid_kp' not in found:
            raise self._error("PID_CALIBRATE gave no result for [%s]"
                              % (section,))
        values = {'control': found.get('control', 'pid')}
        for key in ('pid_Kp', 'pid_Ki', 'pid_Kd'):
            values[key] = found[key.lower()]
        self.nest.update_settings(section, values)
        self._reload_file_sections()
        remove = getattr(configfile, 'remove_section', None)
        if remove is not None:
            remove(section)
        self.restart_pending = True
        self._respond("T%d PID saved to [%s] in %s: Kp=%s Ki=%s Kd=%s."
                      " RESTART Klipper to apply." % (
                          tool, section, self.nest.path, values['pid_Kp'],
                          values['pid_Ki'], values['pid_Kd']))

    def _hardware_status(self, tool, params):
        """What dragonsnest.cfg holds for this hotend's heater and fan
        sections, over the values Klipper is running with."""
        hsec = self._heater_section(params.heater)
        fsec = "heater_fan %s" % (params.fan or self._default_fan_name(tool),)

        def merged(section, keys):
            run = self._running_config.get(section.lower(), {})
            mine = self._file_sections.get(section, {})
            return {k: mine.get(k.lower(), run.get(k.lower())) for k in keys}
        return {'heater_section': hsec, 'fan_section': fsec,
                'heater_in_file': hsec in self._file_sections,
                'fan_in_file': fsec in self._file_sections,
                'heater': merged(hsec, [o for _, o, _ in HEATER_HW]),
                'fan': merged(fsec, [o for _, o, _ in FAN_HW] + ['heater'])}

    def _check_config_conflicts(self, eventtime):
        """Options in dragonsnest.cfg that Klipper is not running with:
        overridden by printer.cfg (read after the include) or by its
        SAVE_CONFIG block."""
        conflicts = []
        for section, opts in self._file_sections.items():
            if TOOL_SECTION_RE.match(section) or section == 'dragons_den':
                continue
            run = self._running_config.get(section.lower())
            if run is None:
                continue
            for key, mine in opts.items():
                theirs = run.get(key)
                if theirs is None or _same_value(mine, theirs):
                    continue
                conflicts.append(
                    "[%s] %s: %s has %s but Klipper runs %s (set again in"
                    " printer.cfg or its SAVE_CONFIG block)"
                    % (section, key, NEST_NAME, mine, theirs))
        self.config_conflicts = conflicts
        for c in conflicts:
            logging.warning("dragons_den: %s", c)

    ##################################################################
    # Dock / undock kinematics
    ##################################################################

    def _dock_xyz(self, tool):
        x, y, z = self.state.docks[tool]
        return x, y, (z if self.floating else None)

    def _align(self, x, z, travel_speed):
        """At safe_y: X to the dock's X; on a floating gantry Z to dock_z
        (rising before the X travel when dock_z is higher)."""
        if z is not None and z > self.toolhead.get_position()[2]:
            self._step(z=z, speed=self.z_speed)
        self._step(x=x, speed=travel_speed)
        if z is not None and z != self.toolhead.get_position()[2]:
            self._step(z=z, speed=self.z_speed)

    def _approach_y(self, dock_y):
        """The calibration wizard's pull-back before it homes: clear_y_dist
        +Y out of the dock (the dock position isn't known yet, so safe_y
        can't be used there)."""
        return dock_y + self.clear_y_dist

    def _dock_tool(self, tool, speed, travel_speed, return_z=None):
        """Drop-off (docking) of the attached hotend. Every step waits for
        the motion queue (toolhead.wait_moves) before the next starts.

          1. Y to safe_y
          2. align X to dock_x (Z to dock_z on a floating gantry) at
             safe_y, then -Y to the dock entry dock_y
          3. dock_extra_y > 0: push on -Y to dock_y - dock_extra_y
          4. X by dock_x_travel (-5 mm) into the dock lock
          5. retract lock_retract_dist (3 mm): unlock
          6. pull straight back +Y to safe_y
          7. extrude lock_engage_dist (0.5 mm): lock the extruder
        (8, park or the next pick-up, is the caller's.)"""
        x, y, z = self._dock_xyz(tool)
        self._safe_y_gate(travel_speed)                         # 1
        self._align(x, z, travel_speed)                         # 2
        self._step(y=y, speed=speed)
        if self.dock_extra_y:                                   # 3
            self._step(y=self._seat_y(y), speed=speed)
        self._step(x=x + self.dock_x_travel, speed=speed)       # 4
        self._lock_step(-self.lock_retract_dist, tool)          # 5
        self._step(y=self._safe_y(), speed=speed)               # 6
        self._lock_step(self.lock_engage_dist, tool)            # 7
        if z is not None and return_z is not None:
            self._step(z=return_z, speed=self.z_speed)

    def _pickup_tool(self, tool, speed, travel_speed, return_z=None):
        """Pick-up (undocking) of a hotend, entering the dock in two
        stages. Every step waits for the motion queue before the next.

          1. Y to safe_y
          2. align X to dock_x + dock_x_travel (the locked slot; Z to
             dock_z on a floating gantry) at safe_y, then -Y to
             dock_y + undock_pre_entry_offset: 5 mm short of the entry,
             without dock_extra_y
          3. retract lock_retract_dist (3 mm): unlock while short
          4. -Y the rest of the way to dock_y - dock_extra_y: the hotend
             seats fully onto the toolhead
          5. X back by -dock_x_travel (+5 mm) to dock_x
          6. pull straight back +Y to safe_y
          7. extrude lock_engage_dist (0.5 mm): lock the hotend on
        (8, offsets and the return, is the caller's.)"""
        x, y, z = self._dock_xyz(tool)
        self._safe_y_gate(travel_speed)                         # 1
        self._align(x + self.dock_x_travel, z, travel_speed)    # 2
        self._step(y=y + self.undock_pre_entry_offset, speed=speed)
        self._lock_step(-self.lock_retract_dist, tool)          # 3
        self._step(y=self._seat_y(y), speed=speed)              # 4
        self._step(x=x, speed=speed)                            # 5
        self._step(y=self._safe_y(), speed=speed)               # 6
        self._lock_step(self.lock_engage_dist, tool)            # 7
        if z is not None and return_z is not None:
            self._step(z=return_z, speed=self.z_speed)

    def change_tool(self, target):
        self._check_tool(target, allow_none=True)
        current = self.state.active_tool
        self._check_sensors_agree()
        if target == current:
            self._respond("T%d already active" % (target,) if target >= 0
                          else "no tool attached")
            return
        if current >= 0:
            self._require_dock(current)
        if target >= 0:
            self._require_dock(target)
            if target != 0 and self.probe_type != 'no_probe' and \
                    not any(self.state.offset(target)):
                self._respond("warning: T%d offset is 0, 0, 0: calibrate it"
                              " (DD_CALIBRATE_OFFSETS) or set it in"
                              " dragonsnest.cfg" % (target,))
        # Unhomed: G28 (+ leveling) instead of an error. The position after
        # homing isn't one to return to: such a swap parks instead
        homed_now = self._ensure_homed()
        th = self.toolhead
        self._ensure_shared_extruder()
        self._run("SAVE_GCODE_STATE NAME=%s" % (TOOLCHANGE_STATE,))
        # Offsets 0,0,0 for the whole dock / undock
        self._reset_offsets()
        wait_temp = self._heater_handoff_start(current, target)
        th.wait_moves()
        # Where the swap started: the new nozzle returns here at the end
        start = th.get_position()
        saved = start[:3]
        safe_z = min(start[2] + self.z_hop, self._max_z())
        self._step(z=safe_z, speed=self.z_speed)
        self._changing = True
        try:
            if current >= 0:
                # Direct swap: no Z move between drop-off and pick-up (on
                # a floating gantry Z goes from one dock_z to the next)
                self._dock_tool(current, self.dock_speed, self.travel_speed,
                                return_z=None if target >= 0 else safe_z)
                self._verify_docked(current)
                self.state.active_tool = -1
                self._save()
                self._heater_handoff_docked(current, target)
            if target >= 0:
                self._pickup_tool(target, self.dock_speed, self.travel_speed,
                                  return_z=safe_z)
                self._verify_attached(target)
                self.state.active_tool = target
                self._save()
        finally:
            self._changing = False
        old = self.state.offset(current)
        new = self.state.offset(target)
        delta = [n - o for n, o in zip(new, old)]
        # RESTORE_GCODE_STATE brings back the G-code offset saved before
        # the change: restore first, then set the offset that belongs
        self._run("RESTORE_GCODE_STATE NAME=%s MOVE=0" % (TOOLCHANGE_STATE,))
        # Only now, undocked, locked and at safe_y: the new hotend's offset
        # (nothing attached: stays 0,0,0)
        self._apply_tool_offsets(target)
        if target >= 0 and not homed_now:
            # Back to the saved position with the new hotend's offsets
            # applied: the new nozzle is where the old one was (XY at
            # safe Z, via safe_y, then Z down last; kept inside the axes)
            status = self._toolhead_status()
            lo, hi = status['axis_minimum'], status['axis_maximum']
            back = [min(max(saved[i] + delta[i], lo[i]), hi[i])
                    for i in range(3)]
            self._travel_xy(back[0], back[1], self.travel_speed)
            self._step(z=back[2], speed=self.z_speed)
        else:
            # nothing attached, or no position from before the swap
            self._park_center()
        th.wait_moves()
        if target >= 0:
            self._apply_tool_tuning(target)
            if wait_temp is not None:
                self._set_heater(self._heater_name(target), wait_temp,
                                 wait=True)
        self._respond("T%d active" % (target,) if target >= 0
                      else "parked, no tool attached")

    ##################################################################
    # Prompts (Mainsail / Fluidd action prompts)
    ##################################################################

    def _prompt(self, title, items, footer=()):
        """items: ('text', str) | ('button', label, gcode, style)
        | ('group', [(label, gcode, style), ...])"""
        out = ["action:prompt_begin %s" % (title,)]
        for item in items:
            if item[0] == 'text':
                out.append("action:prompt_text %s" % (item[1],))
            elif item[0] == 'button':
                out.append("action:prompt_button %s|%s|%s" % item[1:])
            elif item[0] == 'group':
                out.append("action:prompt_button_group_start")
                for b in item[1]:
                    out.append("action:prompt_button %s|%s|%s" % b)
                out.append("action:prompt_button_group_end")
        for b in footer:
            out.append("action:prompt_footer_button %s|%s|%s" % b)
        out.append("action:prompt_show")
        for line in out:
            self.gcode.respond_raw("// " + line)
        # Same content as plain data, so the Dragons Den panel can render
        # the wizard without parsing console output.
        def btn(b):
            return {'label': b[0], 'gcode': b[1], 'style': b[2]}
        mirror = []
        for item in items:
            if item[0] == 'text':
                mirror.append({'type': 'text', 'text': item[1]})
            elif item[0] == 'button':
                mirror.append({'type': 'buttons', 'buttons': [btn(item[1:])]})
            elif item[0] == 'group':
                mirror.append({'type': 'buttons',
                               'buttons': [btn(b) for b in item[1]]})
        self._prompt_state = {'title': title, 'items': mirror,
                              'footer': [btn(b) for b in footer]}

    def _close_prompt(self):
        self._prompt_state = None
        self.gcode.respond_raw("// action:prompt_end")

    @staticmethod
    def _action(name, **params):
        extra = "".join(" %s=%s" % (k.upper(), v)
                        for k, v in sorted(params.items()))
        return "DD_RESPOND ACTION=%s%s" % (name, extra)

    def _cancel_button(self):
        return ("Cancel", self._action('cancel'), "error")

    def _position_text(self):
        pos = self.toolhead.get_position()
        text = "Toolhead: %s" % (_xyz(pos),)
        if (self._wizard or {}).get('assumed'):
            text += " (not homed: relative only)"
        return ('text', text)

    def _jog_items(self, allow_z):
        step = _num(self.jog_step)
        items = [('text', "Jog step %s mm (Z+ moves the nozzle away from"
                          " the bed)" % (step,)),
                 ('group', [(_num(s), "DD_JOG_STEP STEP=%s" % _num(s),
                             "primary" if s == self.jog_step else "secondary")
                            for s in JOG_STEPS])]
        for axis in "XY" + ("Z" if allow_z else ""):
            items.append(('group', [
                ("%s-" % axis, "DD_JOG %s=-%s" % (axis, step), "info"),
                ("%s+" % axis, "DD_JOG %s=%s" % (axis, step), "info")]))
        return items

    def _render(self):
        w = self._wizard
        if w is None or w.get('step') is None:
            return
        render = getattr(self, "_render_%s_%s" % (w['kind'], w['step']),
                         None)
        if render is not None:
            render()

    def _end_wizard(self, message=None):
        kind = (self._wizard or {}).get('kind')
        self._wizard = None
        self._close_prompt()
        # Calibration ran at 0,0,0: the attached hotend's offset again
        if kind in ('docks', 'offsets', 'paper'):
            self._apply_tool_offsets(self.state.active_tool)
        if message:
            self._respond(message)
        # Tools may have been swapped by hand during the wizard
        self._sensor_changed()

    ##################################################################
    # Jogging
    ##################################################################

    def _free_jog_axes(self):
        """Axes the current wizard step lets the user jog while unhomed."""
        w = self._wizard
        if w is None:
            return ""
        if w['kind'] == 'docks' and w['step'] == 'position':
            return "xyz" if self.floating else "xy"
        if w['kind'] == 'offsets' and w['step'] == 'align':
            return "xyz"
        return ""

    def cmd_DD_JOG(self, gcmd):
        delta = [gcmd.get_float(a.upper(), 0.) for a in AXES]
        axes = "".join(a for a, d in zip(AXES, delta) if d)
        if not axes:
            return
        homed = self._homed_axes()
        if any(a not in homed for a in axes):
            free = self._free_jog_axes()
            if not all(a in free for a in axes):
                raise gcmd.error("Dragons Den: home %s before jogging"
                                 % (axes.upper(),))
            self._ensure_kinematic(free)
        pos = self.toolhead.get_position()
        speed = self.z_speed if delta[2] else self.jog_speed
        self.toolhead.manual_move(
            [p + d if d else None for p, d in zip(pos[:3], delta)], speed)
        self._render()

    def cmd_DD_JOG_STEP(self, gcmd):
        self.jog_step = gcmd.get_float('STEP', above=0., maxval=50.)
        self._render()

    ##################################################################
    # Simple commands
    ##################################################################

    def cmd_DD_SELECT_TOOL(self, gcmd):
        self.change_tool(gcmd.get_int('TOOL', minval=-1))

    def cmd_DD_STOW_HOTEND(self, gcmd):
        """Drop off the attached hotend: auto-home (+ leveling) if needed,
        the docking sequence, park at the bed center; no hotend attached
        afterwards. Nothing attached: only a message, no error (so
        PRINT_END can always call it)."""
        if self.state.active_tool < 0 and not self.detached:
            # Offsets always end at 0,0,0, also with nothing to dock
            self._reset_offsets()
            gcmd.respond_info("Dragons Den: No hotend currently attached"
                              " to stow")
            return
        self.change_tool(-1)        # resets the offsets before docking

    def cmd_DD_SET_ACTIVE_TOOL(self, gcmd):
        tool = gcmd.get_int('TOOL', minval=-1)
        self._check_tool(tool, allow_none=True)
        self.state.active_tool = tool
        self.detached = False
        self._save()
        if tool >= 0:
            self._apply_tool_tuning(tool)
        self._respond("active tool set to %s"
                      % ("T%d" % tool if tool >= 0 else "none",))

    def cmd_DD_SET_OFFSET(self, gcmd):
        tool = gcmd.get_int('TOOL', minval=1)
        self._check_tool(tool)
        cur = self.state.offset(tool)
        self.state.offsets[tool] = [gcmd.get_float(a.upper(), c)
                                    for a, c in zip(AXES, cur)]
        self._save()
        self._respond("T%d offset %s" % (tool,
                                         _xyz(self.state.offsets[tool])))

    def cmd_DD_STATUS(self, gcmd):
        lines = ["Dragons Den v%s: %s, probe %s, extruder %s, active %s" % (
            VERSION, self.kinematics_type, self.probe_type, self.extruder_name,
            "T%d" % self.state.active_tool if self.state.active_tool >= 0
            else "none")]
        for tool in range(self.tool_count):
            dock = self.state.docks.get(tool)
            dock_s = "not calibrated" if dock is None else (
                "X=%.3f Y=%.3f" % (dock[0], dock[1])
                + ("" if dock[2] is None else " Z=%.3f" % dock[2]))
            off_s = "reference" if tool == 0 else (
                _xyz(self.state.offsets[tool]) if tool in self.state.offsets
                else "not calibrated")
            lines.append("T%d dock: %s | offset: %s | %s" % (
                tool, dock_s, off_s, self._tool_params(tool).describe()))
        if self.toolhead_present is not None or self.dock_present:
            def pin(v):
                return "n/a" if v is None else ("seated" if v else "empty")
            lines.append("Sensors: toolhead %s | %s | state %s" % (
                pin(self.toolhead_present),
                " ".join("T%d dock %s" % (t, pin(self.dock_present.get(t)))
                         for t in range(self.tool_count)),
                self._tool_state()))
        lines.append("Config: %s" % (self.nest.path,))
        for c in self.config_conflicts:
            lines.append("WARNING: " + c)
        gcmd.respond_info("\n".join(lines))

    def cmd_DD_SET_DOCK(self, gcmd):
        """Dock entry point (bolt heads flush with the entry holes) of one
        tool, by hand: DD_SET_DOCK TOOL=1 X=120 Y=10.5 [Z=..]"""
        tool = gcmd.get_int('TOOL', minval=0)
        self._check_tool(tool)
        cur = self.state.docks.get(tool, [None, None, None])
        x = gcmd.get_float('X', cur[0])
        y = gcmd.get_float('Y', cur[1])
        z = gcmd.get_float('Z', cur[2]) if self.floating else None
        if x is None or y is None:
            raise gcmd.error("Dragons Den: T%d has no dock yet; give X= and"
                             " Y=" % (tool,))
        if self.floating and z is None:
            raise gcmd.error("Dragons Den: a floating gantry dock needs Z=")
        self._check_front_dock(tool, y)
        self._check_seat_y(tool, y)
        self.state.docks[tool] = [x, y, z]
        self._save()
        self._respond("T%d dock set to X=%.3f Y=%.3f%s" % (
            tool, x, y, "" if z is None else " Z=%.3f" % (z,)))

    def cmd_DD_SAVE_LAYOUT(self, gcmd):
        """LAYOUT=<card>:<w>:<h>,... (h 0 = auto height); LAYOUT=none
        removes it. Saved to [dragons_den] panel_layout, no restart."""
        raw = gcmd.get('LAYOUT').strip()
        value = None if raw.lower() in ('', 'none') else raw.lower()
        if value is not None and not LAYOUT_RE.match(value):
            raise gcmd.error("Dragons Den: invalid LAYOUT '%s' (expected"
                             " card:width:height,...)" % (raw,))
        try:
            self.nest.update_sections({'dragons_den': {'panel_layout':
                                                       value}})
        except (IOError, OSError) as e:
            raise self._error("unable to write %s: %s" % (self.nest.path, e))
        self._reload_file_sections()
        self.panel_layout = value or ''
        self._respond("dashboard layout %s" % (
            "saved" if value else "reset to the default"))

    def cmd_DD_QUERY_SENSORS(self, gcmd):
        """Detected / Not Detected for every sensor slot. Probe states are
        from the last QUERY_PROBE (PROBE=1 runs one first)."""
        if gcmd.get_int('PROBE', 0) and self.printer.lookup_object(
                'probe', None) is not None:
            self._run("QUERY_PROBE")
        lines = ["Dragons Den sensors:"]
        for s in self._sensor_list(self.reactor.monotonic()):
            if not s['configured']:
                state = "not configured"
            elif not s['enabled']:
                state = "disabled"
            elif s['detected'] is None:
                state = "unknown"
            else:
                state = "Detected" if s['detected'] else "Not Detected"
            if s['kind'] == 'probe' and s['detected'] is not None:
                state += " (last QUERY_PROBE)"
            lines.append("  %s%s: %s" % (
                s['name'], " (%s)" % (s['pin'],) if s['pin'] else "", state))
        pending = sorted(k for k in self.pending_settings
                         if k.endswith('_enabled'))
        if pending:
            lines.append("  (changed, applies after RESTART: %s)"
                         % (", ".join(pending),))
        gcmd.respond_info("\n".join(lines))

    def cmd_DD_ABORT(self, gcmd):
        self._end_wizard("calibration aborted")

    def cmd_DD_RESPOND(self, gcmd):
        action = gcmd.get('ACTION').lower()
        if action in ('cancel', 'close'):
            self._end_wizard("calibration cancelled" if action == 'cancel'
                             else None)
            return
        w = self._wizard
        if w is None:
            raise gcmd.error("Dragons Den: no calibration wizard is running")
        if action == 'motors_off':
            self._run("M84")
            self._render()
            return
        if action == 'home':
            self._run("G28")
            if w['kind'] == 'offsets' and w.get('tool') is not None:
                self._offsets_goto_target(w['tool'])
            self._render()
            return
        if w['kind'] == 'docks':
            self._docks_action(gcmd, action)
        else:
            self._offsets_action(gcmd, action)

    ##################################################################
    # Dock calibration wizard
    ##################################################################

    def cmd_DD_CALIBRATE_DOCKS(self, gcmd):
        start = gcmd.get_int('TOOL', 0, minval=0, maxval=self.tool_count - 1)
        single = gcmd.get_int('SINGLE', 0, minval=0, maxval=1) == 1
        self._reset_offsets()               # 0,0,0 while calibrating
        self._wizard = {'kind': 'docks', 'step': 'position', 'tool': start,
                        'verified': False, 'single': single}
        self._render()

    def _docks_last(self):
        w = self._wizard
        return w.get('single') or w['tool'] >= self.tool_count - 1

    def _render_docks_position(self):
        tool = self._wizard['tool']
        axes = "X, Y and Z" if self.floating else "X and Y"
        home = "Y, X and Z" if self.floating else "Y and X"
        items = [
            ('text', "1. Attach T%d to the toolhead." % (tool,)),
            ('text', "2. Jog (or turn motors off and push by hand) until the"
                     " tops of the bolt heads sit flush with the T%d dock"
                     " entry holes, centered on them. Do not push past"
                     " them. Align %s." % (tool, axes)),
            ('text', "Docking later pushes on by dock_extra_y (%smm) -Y to"
                     " seat the bolts." % (_num(self.dock_extra_y),)),
            ('text', "Docks are on the front dock bar (low Y); the toolhead"
                     " enters moving -Y and pulls out moving +Y."),
            ('text', "3. Press Accept: the toolhead pulls back %smm in +Y and"
                     " homes %s to measure the dock position."
                     % (_num(self.clear_y_dist), home)),
            ('text', "WARNING: motor skips require restarting the sequence."),
            self._position_text(),
        ]
        items += self._jog_items(allow_z=self.floating)
        items.append(('group', [
            ("Accept", self._action('accept'), "primary"),
            ("Motors off", self._action('motors_off'), "warning")]))
        self._prompt("Dock calibration: T%d (%d/%d)"
                     % (tool, tool + 1, self.tool_count), items,
                     footer=[self._cancel_button()])

    def _render_docks_verify(self):
        tool = self._wizard['tool']
        dock = self.state.docks[tool]
        pos = "X=%.3f Y=%.3f" % (dock[0], dock[1])
        if dock[2] is not None:
            pos += " Z=%.3f" % (dock[2],)
        items = [
            ('text', "Dock T%d saved: %s" % (tool, pos)),
            ('text', "Run slow verification dock?"),
            ('text', "Yes moves to safe_y, then at %s mm/s to the entry"
                     " point, pushes on %smm -Y to seat the bolts, slides X"
                     " %smm, retracts %smm to unlock, pulls back to safe_y"
                     " (Y=%s) and extrudes %smm, leaving T%d in its dock."
                     % (_num(self.verify_speed), _num(self.dock_extra_y),
                        _num(self.dock_x_travel),
                        _num(self.lock_retract_dist), _num(self._safe_y()),
                        _num(self.lock_engage_dist), tool)),
            ('group', [("Yes", self._action('verify_yes'), "primary"),
                       ("No", self._action('verify_no'), "secondary")]),
        ]
        self._prompt("Dock calibration: T%d" % (tool,), items,
                     footer=[self._cancel_button()])

    def _render_docks_swap(self):
        w = self._wizard
        tool = w['tool']
        last = self._docks_last()
        items = []
        if w['verified']:
            items.append(('text', "T%d is parked in its dock." % (tool,)))
        if last:
            items.append(('text', "Dock T%d is calibrated." % (tool,)
                          if w.get('single') else
                          "All %d docks are calibrated." % (self.tool_count,)))
            if not w['verified']:
                items.append(('text', "T%d is still attached." % (tool,)))
            items.append(('button', "Finish", self._action('continue'),
                          "primary"))
        else:
            if not w['verified']:
                items.append(('text', "Manually dock T%d." % (tool,)))
            items.append(('text', "Attach T%d to the toolhead, then press"
                                  " Continue." % (tool + 1,)))
            items.append(('button', "Continue", self._action('continue'),
                          "primary"))
        self._prompt("Dock calibration: T%d" % (tool,), items,
                     footer=[self._cancel_button()])

    def _docks_action(self, gcmd, action):
        w = self._wizard
        tool = w['tool']
        step = w['step']
        if step == 'position' and action == 'accept':
            axes = "xyz" if self.floating else "xy"
            self._ensure_kinematic(axes)

            def pull_back():
                y = self.toolhead.get_position()[1]
                self._move(y=self._approach_y(y), speed=self.dock_speed)
            pos = self._locate_by_homing(
                pull_back, "yxz" if self.floating else "yx")
            # Reject rear positions before anything is saved; the prompt
            # stays on this tool so the user can re-position and retry.
            self._check_front_dock(tool, pos[1])
            self.state.docks[tool] = [pos[0], pos[1],
                                      pos[2] if self.floating else None]
            self.state.active_tool = tool
            self._save()
            self._respond("T%d dock saved at X=%.3f Y=%.3f%s" % (
                tool, pos[0], pos[1],
                " Z=%.3f" % pos[2] if self.floating else ""))
            w['step'] = 'verify'
        elif step == 'verify' and action == 'verify_yes':
            self._ensure_homed("xyz" if self.floating else "xy")
            self._changing = True
            try:
                self._dock_tool(tool, self.verify_speed, self.verify_speed)
                self._verify_docked(tool)
            finally:
                self._changing = False
            self.state.active_tool = -1
            self._save()
            self._park_center(self.verify_speed)
            w['verified'] = True
            w['step'] = 'swap'
        elif step == 'verify' and action == 'verify_no':
            w['verified'] = False
            w['step'] = 'swap'
        elif step == 'swap' and action == 'continue':
            if self._docks_last():
                self._end_wizard("dock calibration complete")
                return
            w['tool'] = tool + 1
            w['verified'] = False
            w['step'] = 'position'
            self.state.active_tool = tool + 1
            self._save()
        else:
            raise gcmd.error("Dragons Den: unexpected action '%s' in step"
                             " '%s'" % (action, step))
        self._render()

    ##################################################################
    # Offset calibration wizard
    ##################################################################

    def _reference(self):
        ref = self.state.reference
        if ref is None or ref['method'] != self.probe_type:
            return None
        return ref['pos']

    def _offset_queue(self, tool):
        if tool is None or tool < 0:
            return list(range(self.tool_count))
        if tool != 0 and self._reference() is None:
            return [0, tool]
        return [tool]

    def cmd_DD_CALIBRATE_OFFSETS(self, gcmd):
        if self.probe_type == 'no_probe':
            lines = ["probe_type is no_probe: no automated offset"
                     " calibration. Manual offsets from %s are active:"
                     % (self.nest.path,)]
            for tool in range(self.tool_count):
                lines.append("  T%d %s%s" % (
                    tool, _xyz(self.state.offset(tool)),
                    " (reference)" if tool == 0 else ""))
            lines.append("Edit offset_x / offset_y / offset_z in each"
                         " [dd_tool Tn] (then RESTART), use DD_SET_OFFSET"
                         " TOOL=n X= Y= Z=, Settings -> Tn in the panel, or"
                         " DD_PAPER_TEST for Z.")
            gcmd.respond_info("\n".join(lines))
            return
        if self.probe_type == 'eddy' and \
                self.printer.lookup_object('probe', None) is None:
            raise gcmd.error("Dragons Den: probe_type eddy needs a configured"
                             " [probe_eddy_current]")
        if self.probe_type == 'sexball' and manual_probe is None:
            raise gcmd.error("Dragons Den: manual_probe is unavailable")
        tool = gcmd.get_int('TOOL', None, minval=-1,
                            maxval=self.tool_count - 1)
        self._reset_offsets()               # 0,0,0 while calibrating
        self._wizard = {'kind': 'offsets', 'step': None, 'queue': [],
                        'tool': None, 'results': {}}
        if tool is None:
            self._wizard['step'] = 'select'
            self._render()
            return
        self._wizard['queue'] = self._offset_queue(tool)
        self._offsets_next(gcmd)

    def _render_offsets_select(self):
        buttons = [("T%d" % t, self._action('select', tool=t),
                    "primary" if t == 0 else "secondary")
                   for t in range(self.tool_count)]
        items = [('text', "Probe type: %s. T0 is the reference (0,0,0);"
                          " calibrate it before the other tools."
                  % (self.probe_type,)),
                 ('button', "All tools", self._action('select', tool=-1),
                  "primary")]
        for i in range(0, len(buttons), 4):
            items.append(('group', buttons[i:i + 4]))
        self._prompt("Tool offset calibration", items,
                     footer=[self._cancel_button()])

    def _can_auto_change(self, tool):
        homed = self._homed_axes()
        if any(a not in homed for a in AXES):
            return False
        cur = self.state.active_tool
        return tool in self.state.docks and (cur < 0
                                             or cur in self.state.docks)

    def _offsets_next(self, gcmd):
        w = self._wizard
        if not w['queue']:
            self._offsets_finish()
            return
        tool = w['queue'].pop(0)
        w['tool'] = tool
        if self.state.active_tool != tool:
            if not self._can_auto_change(tool):
                w['step'] = 'attach'
                self._render()
                return
            self.change_tool(tool)
        self._offsets_measure()

    def _offsets_measure(self):
        w = self._wizard
        w['step'] = 'camera' if self.probe_type == 'usb_camera' else 'align'
        if all(a in self._homed_axes() for a in AXES):
            self._offsets_goto_target(w['tool'])
        self._render()

    def _target_xyz(self):
        """Toolhead position for T0 at the calibration target, or None."""
        if self.probe_type == 'usb_camera':
            return self.camera_position
        if self.probe_type == 'sexball':
            if self.ball_center is None:
                return None
            return [self.ball_center[0], self.ball_center[1],
                    self._ball_top() + self.ball_clearance]
        target = self.eddy_xy_target or self.eddy_z_point
        if target is None:
            return None
        return [target[0], target[1], self.probe_start_z]

    def _offsets_goto_target(self, tool):
        target = self._target_xyz()
        if target is None:
            return
        off = self.state.offset(tool)
        self._safe_travel(target[0] + off[0], target[1] + off[1],
                          target[2] + off[2])

    def _ball_top(self):
        if self.ball_center is not None and len(self.ball_center) == 3:
            return self.ball_center[2] + self.ball_od / 2.
        return self.ball_od

    def _render_offsets_attach(self):
        tool = self._wizard['tool']
        cur = self.state.active_tool
        items = []
        if cur >= 0:
            items.append(('text', "Return T%d to its dock by hand." % (cur,)))
        items += [('text', "Attach T%d to the toolhead, then press"
                           " Continue." % (tool,)),
                  ('button', "T%d attached" % (tool,),
                   self._action('attached'), "primary")]
        self._prompt("Tool offsets: attach T%d" % (tool,), items,
                     footer=[self._cancel_button()])

    def _render_offsets_align(self):
        tool = self._wizard['tool']
        if self.probe_type == 'sexball':
            target = "the center of the calibration ball (OD %s mm)" % (
                _num(self.ball_od),)
            z_note = ("Then lower the nozzle onto the top of the ball with"
                      " TESTZ (paper test) and ACCEPT.")
        else:
            target = "the XY reference target"
            z_note = ("Then the eddy probe measures Z at the probe point%s."
                      % (" (METHOD=%s)" % self.eddy_probe_method
                         if self.eddy_probe_method else ""))
        items = [
            ('text', "Jog the T%d nozzle until it is centered over %s."
             % (tool, target)),
            ('text', "Press OK: Z lifts %smm and the printer homes Y, X and Z"
                     " to measure the position. %s" % (_num(self.z_hop),
                                                       z_note)),
            self._position_text(),
        ]
        items += self._jog_items(allow_z=True)
        items.append(('group', [
            ("OK", self._action('ok'), "primary"),
            ("Motors off", self._action('motors_off'), "warning")]))
        self._prompt("Tool offsets: T%d XY" % (tool,), items,
                     footer=[self._cancel_button()])

    def _render_offsets_camera(self):
        tool = self._wizard['tool']
        homed = all(a in self._homed_axes() for a in AXES)
        items = [
            ('text', "Open http://<printer>/server/dragons_den/camera for the"
                     " live feed with crosshair."),
            ('text', "Center the T%d nozzle on the crosshair and focus it to"
                     " the reference circle, then press Save." % (tool,)),
        ]
        if not homed:
            items.append(('text', "The printer must be homed first."))
            items.append(('button', "Home all", self._action('home'),
                          "warning"))
        else:
            items.append(self._position_text())
            items += self._jog_items(allow_z=True)
            items.append(('button', "Save T%d" % (tool,),
                          self._action('save'), "primary"))
        self._prompt("Tool offsets: T%d camera" % (tool,), items,
                     footer=[self._cancel_button()])

    def _render_offsets_done(self):
        items = []
        for tool, off in sorted(self._wizard['results'].items()):
            items.append(('text', "T%d: %s" % (tool, _xyz(off))))
        items.append(('button', "Close", self._action('close'), "primary"))
        self._prompt("Tool offsets saved", items)

    def _offsets_action(self, gcmd, action):
        w = self._wizard
        step = w['step']
        if step == 'select' and action == 'select':
            tool = gcmd.get_int('TOOL', minval=-1, maxval=self.tool_count - 1)
            w['queue'] = self._offset_queue(tool)
            self._offsets_next(gcmd)
        elif step == 'attach' and action == 'attached':
            self.state.active_tool = w['tool']
            self._save()
            self._offsets_measure()
        elif step == 'align' and action == 'ok':
            self._align_accept(gcmd)
        elif step == 'camera' and action == 'save':
            self._camera_save(gcmd)
        else:
            raise gcmd.error("Dragons Den: unexpected action '%s' in step"
                             " '%s'" % (action, step))

    def _align_accept(self, gcmd):
        w = self._wizard
        tool = w['tool']
        self._ensure_kinematic(AXES)
        pos = self._locate_by_homing(lambda: self._lift(self.z_hop), "yxz")
        w['xy'] = pos[:2]
        self._respond("T%d XY measured at X=%.3f Y=%.3f"
                      % (tool, pos[0], pos[1]))
        if self.probe_type == 'sexball':
            self._safe_travel(pos[0], pos[1],
                              self._ball_top() + self.ball_clearance)
            w['step'] = 'manual_z'
            self._close_prompt()
            self._respond("lower T%d onto the top of the ball with TESTZ"
                          " (paper test), then ACCEPT" % (tool,))
            manual_probe.ManualProbeHelper(self.printer, gcmd,
                                           self._manual_z_done)
            return
        # eddy: every nozzle probes the same spot on the bed
        ref = self._reference() if tool != 0 else None
        off_x = pos[0] - ref[0] if ref else 0.
        off_y = pos[1] - ref[1] if ref else 0.
        point = self.eddy_z_point or pos[:2]
        self._safe_travel(point[0] + off_x, point[1] + off_y,
                          self.probe_start_z)
        cmd = "PROBE"
        if self.eddy_probe_method:
            cmd += " METHOD=%s" % (self.eddy_probe_method,)
        self._run(cmd)
        probe = self.printer.lookup_object('probe')
        z = probe.get_status(self.reactor.monotonic())['last_z_result']
        self._lift(self.z_hop)
        self._offsets_store(tool, [pos[0], pos[1], z])
        self._offsets_next(gcmd)

    def _manual_z_done(self, kin_pos):
        w = self._wizard
        if w is None or w.get('step') != 'manual_z':
            return
        if kin_pos is None:
            self._end_wizard("manual Z probe aborted, calibration stopped")
            return
        xy = w['xy']
        self._lift(self.ball_clearance)
        self._offsets_store(w['tool'], [xy[0], xy[1], kin_pos[2]])
        self._offsets_next(None)

    def _camera_save(self, gcmd):
        self._require_homed(AXES)
        self.toolhead.wait_moves()
        pos = self.toolhead.get_position()[:3]
        self._offsets_store(self._wizard['tool'], pos)
        self._lift(self.z_hop)
        self._offsets_next(gcmd)

    def cmd_DD_CAMERA_SAVE(self, gcmd):
        w = self._wizard
        if w is None or w['kind'] != 'offsets' or w['step'] != 'camera':
            raise gcmd.error("Dragons Den: no usb_camera calibration is"
                             " waiting for Save")
        self._camera_save(gcmd)

    def _offsets_store(self, tool, pos):
        if tool == 0:
            self.state.reference = {'method': self.probe_type,
                                    'pos': list(pos)}
            offset = [0., 0., 0.]
        else:
            ref = self._reference()
            if ref is None:
                raise self._error("calibrate T0 (the reference) first")
            offset = [p - r for p, r in zip(pos, ref)]
            self.state.offsets[tool] = offset
        self._save()
        self._wizard['results'][tool] = offset
        self._respond("T%d offset %s" % (tool, _xyz(offset)))

    def _offsets_finish(self):
        self._apply_tool_offsets(self.state.active_tool)
        self._wizard['step'] = 'done'
        self._wizard['tool'] = None
        self._render()

    ##################################################################
    # Test dock, paper Z-test, settings (used by the Dragons Den panel)
    ##################################################################

    def cmd_DD_TEST_DOCK(self, gcmd):
        """Dock the active tool at verify_speed (front dock, +Y clearance)."""
        tool = self.state.active_tool
        if tool < 0:
            raise gcmd.error("Dragons Den: no tool is attached")
        self._require_dock(tool)
        self._ensure_homed("xyz" if self.floating else "xy")
        self._reset_offsets()               # 0,0,0 while docking
        return_z = None
        if 'z' in self._homed_axes():
            self._lift(self.z_hop)
            return_z = self.toolhead.get_position()[2]
        self._check_sensors_agree()
        self._changing = True
        try:
            self._dock_tool(tool, self.verify_speed, self.verify_speed,
                            return_z)
            self._verify_docked(tool)
        finally:
            self._changing = False
        self.state.active_tool = -1
        self._save()
        self._park_center(self.verify_speed)
        # nothing attached: the offsets stay 0,0,0
        self._respond("T%d slowly docked; no tool attached" % (tool,))

    def _paper_point(self):
        if self.paper_test_point is not None:
            return self.paper_test_point
        status = self._toolhead_status()
        mins, maxs = status['axis_minimum'], status['axis_maximum']
        return [(mins[0] + maxs[0]) / 2., (mins[1] + maxs[1]) / 2.]

    def cmd_DD_PAPER_TEST(self, gcmd):
        """Z-only offset: paper test with the manual probe at one bed spot.
        T0 sets the reference; other tools get offset_z = z - z(T0)."""
        if manual_probe is None:
            raise gcmd.error("Dragons Den: manual_probe is unavailable")
        tool = gcmd.get_int('TOOL', self.state.active_tool,
                            maxval=self.tool_count - 1)
        if tool < 0:
            raise gcmd.error("Dragons Den: no tool attached; pass TOOL=n")
        self._require_homed(AXES)
        if tool != 0 and self.state.paper_ref_z is None:
            raise gcmd.error("Dragons Den: run DD_PAPER_TEST TOOL=0"
                             " first (T0 is the Z reference)")
        if self.state.active_tool != tool:
            if not self._can_auto_change(tool):
                raise gcmd.error("Dragons Den: attach T%d first (or calibrate"
                                 " its dock)" % (tool,))
            self.change_tool(tool)
        self._reset_offsets()               # 0,0,0 while measuring
        point = self._paper_point()
        # each nozzle tests the same bed spot: the target shifts by the
        # tool's offset (a measurement target, not a dock coordinate)
        off = self.state.offset(tool)
        self._safe_travel(point[0] + off[0], point[1] + off[1],
                          self.probe_start_z + off[2])
        self._wizard = {'kind': 'paper', 'step': 'manual_z', 'tool': tool}
        self._close_prompt()
        self._respond("paper test T%d: lower the nozzle with TESTZ until the"
                      " paper just drags, then ACCEPT" % (tool,))
        manual_probe.ManualProbeHelper(self.printer, gcmd, self._paper_done)

    def _paper_done(self, kin_pos):
        w = self._wizard
        if w is None or w.get('kind') != 'paper':
            return
        tool = w['tool']
        if kin_pos is None:
            self._end_wizard("paper test aborted")
            return
        z = kin_pos[2]
        if tool == 0:
            self.state.paper_ref_z = z
            msg = "T0 paper Z reference saved (Z=%.3f)" % (z,)
        else:
            off = self.state.offset(tool)
            new_z = z - self.state.paper_ref_z
            off[2] = new_z
            self.state.offsets[tool] = off
            msg = "T%d Z offset %.3f saved" % (tool, new_z)
        self._save()
        self._lift(self.z_hop)
        self._end_wizard(msg)

    def cmd_DD_SET_CONFIG(self, gcmd):
        """Write [dragons_den] options into dragonsnest.cfg. Klipper reads
        config only at startup, so a RESTART is needed to apply them.
        Values with spaces or "=" can be quoted: CAMERA_URL="/a?b=c"."""
        values = {}
        keys = list(SETTINGS) + [DOCK_PIN % (t,) for t in range(MAX_TOOLS)]
        keys += [DOCK_ENABLED % (t,) for t in range(MAX_TOOLS)]
        for key in keys:
            raw = gcmd.get(key.upper(), None)
            if raw is None:
                continue
            try:
                values[key] = _parse_setting(
                    key, raw.strip(), BOOL_SPEC if key.endswith('_enabled')
                    and key not in SETTINGS else None)
            except ValueError as e:
                raise gcmd.error("Dragons Den: %s" % (e,))
        if not values:
            raise gcmd.error("Dragons Den: no settings given")
        if 'safe_y' in values or 'front_dock_max_y' in values:
            err = self._safe_y_problem(
                values.get('safe_y', self.safe_y),
                values.get('front_dock_max_y', self.front_dock_max_y))
            if err:
                raise gcmd.error("Dragons Den: " + err)
        probe = values.get('probe_type', self.probe_type)
        ball_od = values.get('ball_od', self.ball_od)
        if probe == 'sexball' and not (ball_od or 0.) > 0.:
            raise gcmd.error("Dragons Den: sexball needs ball_od > 0")
        text = {key: _format_setting(value) for key, value in values.items()}
        # Dock sensor pins belong to each hotend's [dd_tool Tn] section; the
        # old dock_sensor_pin_t<n> line in [dragons_den] is commented out
        sections = {'dragons_den': {}}
        for key, value in text.items():
            m = re.match(r"^dock_sensor_(pin_t(\d+)|t(\d+)_enabled)$", key)
            if m:
                tool = int(m.group(2) or m.group(3))
                if tool >= self.tool_count and 'tool_count' not in values:
                    raise gcmd.error("Dragons Den: T%d is beyond tool_count"
                                     " %d" % (tool, self.tool_count))
                sec = (self.tool_sections[tool].section
                       if tool in self.tool_sections
                       else self.nest.tool_section(tool))
                vals = sections.setdefault(sec, {})
                if ("[%s]" % sec) not in self._file_headers():
                    vals.setdefault('tool_number', str(tool))
                option = ('dock_sensor_pin' if m.group(2) is not None
                          else 'dock_sensor_enabled')
                vals[option] = value
                sections['dragons_den'][key] = None
            else:
                sections['dragons_den'][key] = value
        try:
            self.nest.update_sections(sections)
            self._reload_file_sections()
        except (IOError, OSError) as e:
            raise self._error("unable to write %s: %s" % (self.nest.path, e))
        # Display-only options apply at once; the rest after a restart
        live = {k for k in values if SETTINGS.get(k, {}).get('live')}
        for key in live:
            setattr(self, key, values[key])
        if live == set(values):
            self._respond("settings saved to %s (%s)" % (
                self.nest.path, ", ".join("%s=%s" % kv for kv in
                                          sorted(text.items()))))
            return
        self.restart_pending = True
        self.pending_settings.update({k: v for k, v in values.items()
                                      if k not in live})
        self._respond("settings saved to %s (%s). RESTART Klipper to apply."
                      % (self.nest.path,
                         ", ".join("%s=%s" % (k, "unset" if v is None else v)
                                   for k, v in sorted(text.items()))))


# DD_SET_CONFIG options. "probe" names the probe_type the option belongs to
# (the panel shows it only for that probe); "optional" options accept "none"
# to comment them out so the default applies again.
SETTINGS = {
    'tool_count': {'kind': 'int', 'min': 1, 'max': MAX_TOOLS},
    'kinematics_type': {'kind': 'choice', 'choices': tuple(KINEMATICS_TYPES)},
    'probe_type': {'kind': 'choice', 'choices': tuple(PROBE_TYPES)},
    'dock_x_travel': {'kind': 'float'},
    'lock_retract_dist': {'kind': 'float', 'min': 0.},
    'lock_engage_dist': {'kind': 'float', 'min': 0.},
    'auto_home_leveling': {'kind': 'choice', 'choices': tuple(LEVELING)},
    'clear_y_dist': {'kind': 'float', 'above': 0.},
    'dock_extra_y': {'kind': 'float', 'min': 0.},
    'undock_pre_entry_offset': {'kind': 'float', 'min': 0.},
    'front_dock_max_y': {'kind': 'float', 'optional': True},
    'safe_y': {'kind': 'float', 'optional': True},
    'probe_start_z': {'kind': 'float', 'above': 0.},
    # sensors (dock_sensor_pin_t<n> are handled through DOCK_PIN)
    'toolhead_sensor_pin': {'kind': 'pin', 'optional': True},
    'toolhead_sensor_enabled': {'kind': 'bool'},
    'dock_sensors_enabled': {'kind': 'bool'},
    # sexball
    'ball_od': {'kind': 'float', 'min': 0., 'probe': 'sexball'},
    'ball_center': {'kind': 'floats', 'count': (2, 3), 'optional': True,
                    'probe': 'sexball'},
    'ball_clearance': {'kind': 'float', 'min': 0., 'probe': 'sexball'},
    # eddy
    'eddy_xy_target': {'kind': 'floats', 'count': (2,), 'optional': True,
                       'probe': 'eddy'},
    'eddy_z_point': {'kind': 'floats', 'count': (2,), 'optional': True,
                     'probe': 'eddy'},
    'eddy_probe_method': {'kind': 'str', 'optional': True, 'probe': 'eddy'},
    # usb_camera
    'camera_position': {'kind': 'floats', 'count': (3,), 'optional': True,
                        'probe': 'usb_camera'},
    'camera_url': {'kind': 'str', 'probe': 'usb_camera'},
    'camera_circle_px': {'kind': 'int', 'min': 1, 'probe': 'usb_camera'},
    'camera_flip_x': {'kind': 'bool', 'probe': 'usb_camera', 'live': True},
    'camera_flip_y': {'kind': 'bool', 'probe': 'usb_camera', 'live': True},
}


DOCK_PIN = "dock_sensor_pin_t%d"
DOCK_ENABLED = "dock_sensor_t%d_enabled"
BOOL_SPEC = {'kind': 'bool'}
# Quick color names (DD_SET_HOTEND COLOR=red); otherwise #RRGGBB
COLOR_NAMES = {'red': 'E53935', 'green': '43A047', 'black': '212121',
               'purple': '8E24AA', 'blue': '1E88E5', 'orange': 'FB8C00',
               'yellow': 'FDD835', 'white': 'FAFAFA'}
LAYOUT_RE = re.compile(r"^[a-z]+:\d{1,2}:\d{1,2}(,[a-z]+:\d{1,2}:\d{1,2})*$")
COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def _parse_color(raw):
    """'RRGGBB', '#RRGGBB', '"#RRGGBB"', 'RGB', a COLOR_NAMES name ->
    'RRGGBB' (bare uppercase hex, no '#'); none -> None"""
    text = str(raw).strip().strip('"\'').strip()
    if text.lower() == 'none':
        return None
    if not text:
        # G-code drops everything from "#" on: COLOR=#ff0000 arrives empty
        raise ValueError("empty color: write it without '#' (COLOR=ff0000),"
                         " or COLOR=none to clear it")
    if text.lower() in COLOR_NAMES:
        return COLOR_NAMES[text.lower()]
    m = COLOR_RE.match(text)
    if not m:
        raise ValueError("invalid color '%s' (expected #RRGGBB or one of %s)"
                         % (raw, ", ".join(sorted(COLOR_NAMES))))
    hexa = m.group(1).upper()
    if len(hexa) == 3:
        hexa = "".join(c * 2 for c in hexa)
    return hexa


def _format_color(color):
    """Saved without '#': Klipper reads " #" as the start of a comment"""
    return color
PIN_SPEC = {'kind': 'pin', 'optional': True}
PIN_RE = re.compile(r"^[!^~]*[A-Za-z0-9_]+(:[A-Za-z0-9_]+)?$")
BOOLS = {'true': True, '1': True, 'yes': True, 'on': True,
         'false': False, '0': False, 'no': False, 'off': False}


def _parse_setting(key, raw, spec=None):
    if spec is None:
        spec = SETTINGS[key] if key in SETTINGS else PIN_SPEC
    kind = spec['kind']
    if spec.get('optional') and raw.lower() in ('', 'none'):
        return None
    try:
        if kind == 'int':
            value = int(raw)
        elif kind == 'float':
            value = float(raw)
        elif kind == 'floats':
            value = [float(p) for p in raw.split(',') if p.strip()]
            if len(value) not in spec['count']:
                raise ValueError(raw)
        elif kind == 'choice':
            value = raw.lower()
            if value not in spec['choices']:
                raise ValueError(raw)
        elif kind == 'bool':
            value = BOOLS[raw.lower()]
        elif kind == 'pin':
            if not PIN_RE.match(raw):
                raise ValueError(raw)
            value = raw
        else:
            if not raw or '\n' in raw or raw.lower() == 'none':
                raise ValueError(raw)
            value = raw
    except (ValueError, KeyError):
        expect = ""
        if kind == 'floats':
            expect = " (expected %s comma separated numbers)" % (
                " or ".join(str(c) for c in spec['count']),)
        elif kind == 'choice':
            expect = " (one of %s)" % (", ".join(spec['choices']),)
        elif kind == 'bool':
            expect = " (True or False)"
        elif kind == 'pin':
            expect = " (a pin name such as ^PG11 or toolboard:PB5)"
        raise ValueError("invalid %s '%s'%s" % (key, raw, expect))
    if 'min' in spec and value < spec['min']:
        raise ValueError("%s must be >= %s" % (key, spec['min']))
    if 'max' in spec and value > spec['max']:
        raise ValueError("%s must be <= %s" % (key, spec['max']))
    if 'above' in spec and value <= spec['above']:
        raise ValueError("%s must be > %s" % (key, spec['above']))
    return value


def _format_setting(value):
    if value is None:
        return None
    if isinstance(value, float):
        return ("%.4f" % value).rstrip('0').rstrip('.')
    if isinstance(value, list):
        return ", ".join(_format_setting(v) for v in value)
    return str(value)


RETRACT_KEYS = ('retract_length', 'retract_speed', 'unretract_extra_length',
                'unretract_speed')
# DD_SET_TOOL_PARAMS parameter -> ToolParams attribute / config option
# DD_SET_HOTEND parameter -> ToolParams attribute, [dd_tool Tn] option
TOOL_FLOATS = (
    ('PRESSURE_ADVANCE', 'pressure_advance', 'pressure_advance'),
    ('PRESSURE_ADVANCE_SMOOTH_TIME', 'smooth_time',
     'pressure_advance_smooth_time'),
    ('SMOOTH_TIME', 'smooth_time', 'pressure_advance_smooth_time'),
    ('RETRACT_LENGTH', 'retract_length', 'retract_length'),
    ('RETRACT_SPEED', 'retract_speed', 'retract_speed'),
    ('UNRETRACT_EXTRA_LENGTH', 'unretract_extra_length',
     'unretract_extra_length'),
    ('UNRETRACT_SPEED', 'unretract_speed', 'unretract_speed'),
    ('STANDBY_TEMP', 'standby_temp', 'standby_temp'))
_FLOAT = {'kind': 'float'}
# DD_SET_HOTEND parameter -> option of the hotend's heater section
# ([extruder] for T0, heater-only [extruderN] for Tn)
HEATER_HW = (
    ('NOZZLE_DIAMETER', 'nozzle_diameter', {'kind': 'float', 'above': 0.}),
    ('FILAMENT_DIAMETER', 'filament_diameter', {'kind': 'float',
                                                'above': 0.}),
    ('HEATER_PIN', 'heater_pin', {'kind': 'pin'}),
    ('SENSOR_TYPE', 'sensor_type', {'kind': 'str'}),
    ('SENSOR_PIN', 'sensor_pin', {'kind': 'pin'}),
    ('MIN_TEMP', 'min_temp', _FLOAT),
    ('MAX_TEMP', 'max_temp', {'kind': 'float', 'above': 0.}),
    ('MAX_POWER', 'max_power', {'kind': 'float', 'above': 0., 'max': 1.}),
    ('MIN_EXTRUDE_TEMP', 'min_extrude_temp', {'kind': 'float', 'min': 0.}),
    ('CONTROL', 'control', {'kind': 'choice',
                            'choices': ('pid', 'watermark')}),
    ('PID_KP', 'pid_Kp', _FLOAT),
    ('PID_KI', 'pid_Ki', _FLOAT),
    ('PID_KD', 'pid_Kd', _FLOAT))
# ... and of its [heater_fan <fan>] section
FAN_HW = (
    ('FAN_PIN', 'pin', {'kind': 'pin'}),
    ('FAN_MAX_POWER', 'max_power', {'kind': 'float', 'above': 0.,
                                    'max': 1.}),
    ('FAN_HEATER_TEMP', 'heater_temp', {'kind': 'float', 'min': 0.}))
# Filled in when DD_SET_HOTEND creates a heater-only [extruderN]
NEW_HEATER_DEFAULTS = (('nozzle_diameter', 0.4), ('filament_diameter', 1.75),
                       ('min_temp', 0.), ('max_temp', 300.),
                       ('min_extrude_temp', 170.), ('control', 'pid'),
                       ('pid_Kp', 22.2), ('pid_Ki', 1.08), ('pid_Kd', 114.))


def _same_value(a, b):
    try:
        return abs(float(a) - float(b)) < 1e-6
    except (TypeError, ValueError):
        return str(a).strip().lower() == str(b).strip().lower()


class ToolParams:
    """Per-hotend settings from an optional [dragons_den T<n>] section.

    The extruder is shared, so these are what changes with the hotend: its
    heater, its pressure advance and its retraction. None means "use the
    shared extruder's configured value"."""
    def __init__(self, tool, heater=None, extruder=None):
        self.tool = tool
        self.heater = heater
        self.extruder = extruder   # always the shared extruder
        self.fan = None            # [heater_fan <name>] of this hotend
        self.section = TOOL_SECTION % (tool,)
        self.dock_sensor_pin = None
        self.dock_sensor_enabled = None   # None: not set, on
        self.color = None                 # 'RRGGBB' (no '#') or None
        self.pressure_advance = None
        self.smooth_time = None
        self.retract_length = None
        self.retract_speed = None
        self.unretract_extra_length = None
        self.unretract_speed = None
        self.standby_temp = 0.

    @classmethod
    def from_config(cls, config):
        parts = config.get_name().split()
        if len(parts) != 2 or not re.match(r"^[Tt]\d+$", parts[1]):
            raise config.error("Section must be named [dd_tool T<n>]")
        tool = int(parts[1][1:])
        if tool >= MAX_TOOLS:
            raise config.error("[%s]: tool must be below %d"
                               % (config.get_name(), MAX_TOOLS))
        number = config.getint('tool_number', tool, minval=0)
        if number != tool:
            raise config.error("[%s]: tool_number %d does not match the"
                               " section name" % (config.get_name(), number))
        self = cls(tool)
        heater = config.get('heater', None)
        self.heater = heater.strip() if heater else None
        extruder = config.get('extruder', None)
        self.extruder = extruder.strip() if extruder else None
        fan = config.get('fan', None)
        self.fan = fan.strip() if fan else None
        self.section = config.get_name()
        pin = config.get('dock_sensor_pin', None)
        self.dock_sensor_pin = pin.strip() if pin else None
        self.dock_sensor_enabled = config.getboolean('dock_sensor_enabled',
                                                     None)
        try:
            color = config.get('color', None)
            self.color = _parse_color(color) if color else None
        except ValueError as e:
            raise config.error("[%s] %s" % (config.get_name(), e))
        # Dock coordinates and the offset are written by dragons_den and
        # read back through NestStore; read here so Klipper accepts them
        for key in ('dock_x', 'dock_y', 'dock_z', 'offset_x', 'offset_y',
                    'offset_z'):
            config.getfloat(key, None)
        self.pressure_advance = config.getfloat('pressure_advance', None,
                                                minval=0.)
        self.smooth_time = config.getfloat(
            'pressure_advance_smooth_time',
            config.getfloat('smooth_time', None, minval=0.), minval=0.)
        for key in RETRACT_KEYS:
            setattr(self, key, config.getfloat(key, None, minval=0.))
        self.standby_temp = config.getfloat('standby_temp', 0., minval=0.)
        return self

    def status(self):
        out = {'heater': self.heater, 'extruder': self.extruder,
               'fan': self.fan, 'standby_temp': self.standby_temp,
               'section': self.section,
               'dock_sensor_pin': self.dock_sensor_pin,
               'dock_sensor_enabled': self.dock_sensor_enabled,
               'color': self.color,
               'pressure_advance': self.pressure_advance,
               'smooth_time': self.smooth_time}
        for key in RETRACT_KEYS:
            out[key] = getattr(self, key)
        return out

    def describe(self):
        bits = ["heater %s" % (self.heater,)]
        if self.color:
            bits.append("color %s" % (self.color,))
        if self.fan:
            bits.append("fan %s" % (self.fan,))
        if self.pressure_advance is not None:
            bits.append("PA %s" % (_num(self.pressure_advance),))
        if self.retract_length is not None:
            bits.append("retract %s" % (_num(self.retract_length),))
        if self.standby_temp:
            bits.append("standby %s" % (_num(self.standby_temp),))
        return ", ".join(bits)


class ToolMacroStatus:
    """Published as "gcode_macro T<n>" next to the native T<n> command, so
    Mainsail's tool buttons show the hotend's color dot and the active
    tool, as they do for a T<n> macro with variable_color/variable_active."""
    def __init__(self, den, tool):
        self.den = den
        self.tool = tool

    def get_status(self, eventtime=None):
        return self.den._tool_macro_status(self.tool)


def load_config(config):
    return DragonsDen(config)


def load_config_prefix(config):
    """[dragons_den T<n>]: the older name of [dd_tool T<n>]"""
    return ToolParams.from_config(config)
