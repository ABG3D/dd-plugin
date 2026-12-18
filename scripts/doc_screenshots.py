#!/usr/bin/env python3
"""Render the screenshots in documentation/images/.

The panel page (moonraker/dragons_den_panel.html) is loaded in headless
Chrome with Moonraker's HTTP API replaced by canned answers. The
printer.dragons_den status in those answers comes from the real
klippy/extras/dragons_den.py, run against the Klipper stand-ins in tests/,
so every screenshot shows what the module reports in that situation.

Usage (on a machine with Google Chrome or Chromium):
  python3 scripts/doc_screenshots.py [--chrome PATH] [--out DIR]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "klippy", "extras"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import dragons_den  # noqa: E402
from fake_klipper import FakeConfig, FakePrinter  # noqa: E402

CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "google-chrome", "chromium", "chromium-browser",
]
WIDTH = 1000

# Simulated nozzle camera frame for the usb_camera card
CAMERA_SVG = (
    "data:image/svg+xml;utf8,"
    "<svg xmlns='http://www.w3.org/2000/svg' width='640' height='480'>"
    "<defs><radialGradient id='g'><stop offset='0' stop-color='%23bbb'/>"
    "<stop offset='1' stop-color='%23333'/></radialGradient></defs>"
    "<rect width='640' height='480' fill='%23202020'/>"
    "<circle cx='328' cy='236' r='70' fill='url(%23g)'/>"
    "<circle cx='328' cy='236' r='14' fill='%23111'/>"
    "<text x='24' y='44' fill='%23888' font-family='sans-serif'"
    " font-size='22'>CAM</text></svg>")


######################################################################
# Printer states, produced by the real module
######################################################################

def build_printer(tmp, tool_count=3, dock_sensors=True, **options):
    """Three hotends: [extruder] + heater-only [extruder1]/[extruder2],
    one [heater_fan] each, toolhead and dock sensors, calibrated docks."""
    # dragonsnest.cfg from the template: the hardware sections the Hotends
    # card shows; Klipper "runs" the same values (no overrides)
    os.makedirs(os.path.join(tmp, "dragons-den"))
    nest = os.path.join(tmp, "dragons-den", "dragonsnest.cfg")
    shutil.copy(os.path.join(ROOT, "dragons-den", "dragonsnest.cfg"), nest)
    store = dragons_den.NestStore(nest)
    store.update_sections(EXTRA_HOTEND)
    printer = FakePrinter(os.path.join(tmp, "printer.cfg"))
    printer.configfile.config = store.read_sections()
    printer.add_object('filament_switch_sensor runout', SensorStub(
        {'filament_detected': True, 'enabled': True}))
    printer.add_object('probe', SensorStub({'last_query': False}))
    for t in range(1, tool_count):
        printer.add_extruder("extruder%d" % t, stepper=False)
    printer.add_heater_fan("hotend_fan", ("extruder",))
    for t in range(1, tool_count):
        printer.add_heater_fan("hotend_fan%d" % t, ("extruder%d" % t,))
    for t in range(tool_count):
        name = "dd_tool T%d" % t
        opts = {'tool_number': t, 'extruder': 'extruder',
                'heater': 'extruder' if t == 0 else 'extruder%d' % t,
                'fan': 'hotend_fan' if t == 0 else 'hotend_fan%d' % t,
                'pressure_advance': [0.04, 0.045, 0.05][t % 3],
                'dock_sensor_pin': "^PG1%d" % (2 + t),
                'color': COLORS[t % len(COLORS)]}
        printer.add_object(name, dragons_den.load_config_prefix(
            FakeConfig(printer, opts, name=name)))
    base = {'tool_count': tool_count, 'kinematics_type': 'fixed_gantry',
            'probe_type': 'usb_camera', 'camera_url': CAMERA_SVG,
            'camera_position': '150, 20, 10', 'toolhead_sensor_pin': '^PG11',
            'dock_sensors_enabled': str(dock_sensors)}
    base.update(options)
    den = dragons_den.load_config(FakeConfig(printer, base))
    printer.send_event("klippy:connect")
    printer.send_event("klippy:ready")
    den.state.docks = {0: [50., 10., None], 1: [120.25, 10.5, None],
                       2: [190., 10.25, None]}
    den.state.offsets = {1: [0.125, -0.25, 0.05], 2: [-0.3, 0.41, -0.08]}
    den._save()
    printer.gcode.run("G28")
    printer.toolhead.manual_move([150., 120., 10.], 100.)
    return printer, den


COLORS = ['E53935', '1E88E5', '43A047', '8E24AA']   # stored without '#'


class SensorStub:
    """A filament sensor / probe object: only get_status is read"""
    def __init__(self, status):
        self.status = status

    def get_status(self, eventtime=None):
        return self.status


# A third hotend, added to the template's two
EXTRA_HOTEND = {
    'extruder2': {'nozzle_diameter': '0.600', 'filament_diameter': '1.750',
                  'heater_pin': 'EBBCan:PB11',
                  'sensor_type': 'ATC Semitec 104NT-4-R025H42G',
                  'sensor_pin': 'EBBCan:PA5', 'min_temp': '0',
                  'max_temp': '300', 'max_power': '1.0',
                  'min_extrude_temp': '170', 'control': 'pid',
                  'pid_Kp': '23.9', 'pid_Ki': '1.21', 'pid_Kd': '118.2'},
    'heater_fan hotend_fan2': {'pin': 'EBBCan:PA2', 'max_power': '1.0',
                               'heater': 'extruder2', 'heater_temp': '50.0'},
}


def seat(printer, toolhead, docks):
    buttons = printer.lookup_object('buttons')
    for tool, seated in docks.items():
        pin = "^PG1%d" % (2 + tool)
        if pin in buttons.callbacks:
            buttons.press(pin, seated)
    buttons.press("^PG11", toolhead)


def heat(printer, temps, fans):
    for name, (temp, target) in temps.items():
        h = printer.heaters.lookup_heater(name)
        h.target = target
        h.temperature = temp
    for name, speed in fans.items():
        printer.objects['heater_fan ' + name].speed = speed


def status(printer, den, manual_probe=None):
    st = den.get_status()
    # As on a printer: real stream URL in the form, real config path
    st['settings']['camera_url'] = '/webcam/?action=stream'
    st['nest_file'] = '/home/pi/printer_data/config/dragons-den/dragonsnest.cfg'
    # FakeHeater reports temperature == target; use the simulated reading
    for t, tool in st['tools'].items():
        h = printer.heaters.lookup_heater(tool['heater'])
        tool['temperature'] = getattr(h, 'temperature', h.target)
    return {
        'dragons_den': st,
        'toolhead': {'position': printer.toolhead.get_position(),
                     'homed_axes': 'xyz'},
        'webhooks': {'state': 'ready'},
        'manual_probe': manual_probe or {},
        'heaters': {'available_heaters': printer.heaters.get_all_heaters()},
    }


def scenarios(tmp):
    out = {}
    # Printing with T1: all sensors agree, hotends at temperature
    p, den = build_printer(os.path.join(tmp, "a"))
    seat(p, True, {0: True, 1: False, 2: True})
    heat(p, {'extruder': (24.8, 0.), 'extruder1': (239.6, 240.),
             'extruder2': (148.9, 150.)},
         {'hotend_fan': 0., 'hotend_fan1': 1., 'hotend_fan2': 1.})
    out['main'] = status(p, den)
    # Dock calibration wizard open + Klipper's manual probe (paper test)
    p.gcode.run("DD_CALIBRATE_DOCKS TOOL=1 SINGLE=1")
    out['wizard'] = status(p, den, manual_probe={
        'is_active': True, 'z_position': 0.25, 'z_position_lower': 0.2,
        'z_position_upper': 0.3})
    # Hotend lost during a print, and an option overridden by printer.cfg
    p, den = build_printer(os.path.join(tmp, "b"))
    p.add_print_stats()
    seat(p, True, {0: True, 1: False, 2: True})
    p.objects['print_stats'].state = 'printing'
    heat(p, {'extruder1': (238.2, 240.)}, {'hotend_fan1': 1.})
    seat(p, False, {})
    den.config_conflicts = [
        "[extruder1] pid_kp: dragonsnest.cfg has 22.2 but Klipper runs 30.0"
        " (set again in printer.cfg or its SAVE_CONFIG block)"]
    out['detached'] = status(p, den)
    # Build without dock sensors, hotend pushed on by hand
    p, den = build_printer(os.path.join(tmp, "c"), dock_sensors=False)
    seat(p, True, {})
    out['nodocks'] = status(p, den)
    # No calibration probe: manual offsets from dragonsnest.cfg
    p, den = build_printer(os.path.join(tmp, "d"), probe_type='no_probe')
    seat(p, True, {0: True, 1: False, 2: True})
    out['noprobe'] = status(p, den)
    # Camera flipped horizontally (the "CAM" label shows mirrored)
    p, den = build_printer(os.path.join(tmp, "f"), camera_flip_x='True')
    seat(p, True, {0: True, 1: False, 2: True})
    out['camflip'] = status(p, den)
    # PID tuning T1 at 200 C (the Settings T1 tab shows it live)
    p, den = build_printer(os.path.join(tmp, "e"))
    heat(p, {'extruder1': (187.3, 200.)}, {'hotend_fan1': 1.})
    den.pid_tuning = {'tool': 1, 'heater': 'extruder1', 'target': 200.}
    out['pidtune'] = status(p, den)
    return out


######################################################################
# Page + headless Chrome
######################################################################

MOCK = """<script>
(function () {
  const Q = new URLSearchParams(location.search);
  const DATA = %(data)s;
  const S = DATA[Q.get('state') || 'main'];
  const UI = {mode: Q.get('theme') || 'dark', primary: '#2196F3'};
  const j = (d) => ({ok: true, status: 200, json: async () => d});
  window.fetch = async (u) => {
    if (u.includes('objects/query')) return j({result: {status: S}});
    if (u.includes('objects/list')) return j({result: {objects:
      Object.keys(S.dragons_den.tools).map(t => 'heater_fan ' + S.dragons_den.tools[t].fan)}});
    if (u.includes('uiSettings')) return j({result: {value: UI}});
    if (u.includes('gcode_store')) return j({result: {gcode_store: [
      {type: 'command', message: 'T1'},
      {type: 'response', message: '// Dragons Den: T1 active'},
      {type: 'command', message: 'DD_STATUS'},
      {type: 'response', message: '// Dragons Den v0.0.1: fixed_gantry, probe usb_camera, extruder extruder, active T1'}]}});
    return {ok: false, status: 404, json: async () => ({}), text: async () => ''};
  };
  const only = Q.get('only');
  if (Q.get('drawer')) {
    const css = document.createElement('style');
    css.textContent = 'header, main, #drawer-scrim {display:none !important}' +
      '#drawer {display:block !important; position:static !important; width:100%% !important; box-shadow:none !important}';
    document.head.appendChild(css);
  }
  if (only) {
    const css = document.createElement('style');
    css.textContent = 'main > section:not(#' + only + '){display:none !important}' +
      'main{display:block !important} main > section{margin:0 !important}' +
      (Q.get('header') ? '' : 'header{display:none !important}');
    document.head.appendChild(css);
  }
  window.addEventListener('load', () => setTimeout(() => {
    if (Q.get('drawer')) window.ddOpenSettings(true, Q.get('drawer'));
    if (Q.get('edit')) window.ddSetEditing(true);
  }, 1200));
  window.addEventListener('load', () => setTimeout(() => {
    const target = Q.get('drawer') ? document.getElementById('drawer')
                 : only ? document.getElementById(only) : document.querySelector('main');
    // Cards can reach below their grid rows while images load: use the
    // lowest visible card, not the grid's own box
    let bottom = target.getBoundingClientRect().bottom;
    for (const c of target.querySelectorAll(':scope > *')) {
      if (c.offsetParent !== null) bottom = Math.max(bottom, c.getBoundingClientRect().bottom);
    }
    document.documentElement.dataset.shotHeight = Math.ceil(bottom + window.scrollY + 12);
  }, 2500));
})();
</script>
"""

# (file, state, card or None for the whole page, theme, extra)
SHOTS = [
    ("panel-overview.png", "main", None, "dark", {'header': '1'}),
    # A desktop window as it really is (fixed size, not the whole page):
    # the background artwork behind the translucent cards
    ("panel-background.png", "main", None, "dark",
     {'header': '1', '_width': 1600, '_height': 900}),
    ("panel-edit-layout.png", "main", None, "dark", {'header': '1', 'edit': '1'}),
    ("panel-light.png", "main", "card-indicator", "light", {'header': '1', '_width': 760}),
    ("card-attached-tool.png", "main", "card-indicator", "dark", {'_width': 520}),
    ("card-sensors.png", "main", "card-sensors", "dark", {'_width': 520}),
    ("card-tools.png", "main", "card-tools", "dark", {'_width': 520}),
    ("card-hotends.png", "main", "card-hotends", "dark", {}),
    ("card-docks.png", "main", "card-docks", "dark", {}),
    ("card-offsets.png", "camflip", "card-offsets", "dark", {}),
    ("card-offsets-no-probe.png", "noprobe", "card-offsets", "dark",
     {'_width': 520}),
    ("card-wizard.png", "wizard", "card-prompt", "dark", {}),
    ("card-paper-test.png", "wizard", "card-probe", "dark", {}),
    ("card-detached.png", "detached", "card-indicator", "dark", {'_width': 520}),
    ("card-conflicts.png", "detached", "card-hotends", "dark", {}),
    ("card-no-dock-sensors.png", "nodocks", "card-indicator", "dark", {'_width': 520}),
    ("settings-layout.png", "main", None, "dark",
     {'drawer': 'layout', '_width': 640}),
    ("settings-toolhead.png", "main", None, "dark",
     {'drawer': 'toolhead', '_width': 640}),
    ("settings-hotend.png", "pidtune", None, "dark",
     {'drawer': 'T1', '_width': 640}),
]


def find_chrome(path=None):
    for c in ([path] if path else CHROME_CANDIDATES):
        if c and (os.path.exists(c) or shutil.which(c)):
            return c if os.path.exists(c) else shutil.which(c)
    raise SystemExit("Chrome/Chromium not found; pass --chrome")


def chrome(binary, args):
    base = [binary, "--headless=new", "--disable-gpu", "--hide-scrollbars",
            "--no-first-run", "--allow-file-access-from-files",
            "--virtual-time-budget=4000", "--force-device-scale-factor=2"]
    return subprocess.run(base + args, capture_output=True, text=True,
                          timeout=120)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--chrome")
    ap.add_argument("--out", default=os.path.join(ROOT, "documentation",
                                                  "images"))
    args = ap.parse_args(argv)
    binary = find_chrome(args.chrome)
    os.makedirs(args.out, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        data = scenarios(tmp)
        with open(os.path.join(ROOT, "moonraker",
                               "dragons_den_panel.html")) as f:
            html = f.read()
        html = html.replace("<script>", MOCK % {'data': json.dumps(data)} +
                            "<script>", 1)
        # The panel background, as install.sh puts it in <config>/.theme
        html = html.replace("/server/files/config/.theme/dragons-den-bg.png",
                            "file://" + urllib.parse.quote(os.path.join(
                                ROOT, "theme", "dragons-den-bg.png")))
        page = os.path.join(tmp, "panel.html")
        with open(page, "w") as f:
            f.write(html)
        for name, state, card, theme, extra in SHOTS:
            q = {'state': state, 'theme': theme}
            if card:
                q['only'] = card
            width = extra.get('_width', WIDTH)
            q.update({k: v for k, v in extra.items()
                      if k not in ('_width', '_height')})
            url = "file://%s?%s" % (page, "&".join(
                "%s=%s" % kv for kv in q.items()))
            dom = chrome(binary, ["--window-size=%d,1200" % width,
                                  "--dump-dom", url]).stdout
            marker = 'data-shot-height="'
            if marker not in dom:
                raise SystemExit("%s: page did not render" % (name,))
            height = extra.get('_height') or int(
                dom.split(marker, 1)[1].split('"', 1)[0])
            dest = os.path.join(args.out, name)
            res = chrome(binary, ["--window-size=%d,%d" % (width, height),
                                  "--screenshot=%s" % (dest,), url])
            if not os.path.exists(dest):
                raise SystemExit("%s: %s" % (name, res.stderr))
            print("%-28s %dx%d" % (name, width, height))
    return 0


if __name__ == '__main__':
    sys.exit(main())
