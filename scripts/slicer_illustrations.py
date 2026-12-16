#!/usr/bin/env python3
"""Render the slicer setup illustrations in documentation/images/.

These are annotated illustrations of the OrcaSlicer and PrusaSlicer
settings pages a Dragons Den printer needs, not screenshots of the slicers:
each shows the page path, the fields to set and the values, with numbered
notes. They are rendered from HTML with headless Chrome, like
scripts/doc_screenshots.py.

Usage (on a machine with Google Chrome or Chromium):
  python3 scripts/slicer_illustrations.py [--chrome PATH] [--out DIR]
"""
import argparse
import html
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from doc_screenshots import chrome, find_chrome  # noqa: E402

WIDTH = 900

# Slicer G-code, the same text as in documentation/README.md
PRUSA_START = (
    "PRINT_START TOOL={initial_tool}"
    " BED={first_layer_bed_temperature[initial_tool]}"
    " EXTRUDER={first_layer_temperature[initial_tool]}"
    " T0_TEMP={first_layer_temperature[0]}"
    " T1_TEMP={first_layer_temperature[1]}"
    " T2_TEMP={first_layer_temperature[2]}")
PRUSA_TOOLCHANGE = (
    "M104 S{temperature[next_extruder]} T{next_extruder}"
    " ; heat the next hotend\n"
    "T{next_extruder} ; Dragons Den tool change")
ORCA_START = (
    "PRINT_START TOOL=[initial_tool]"
    " BED=[bed_temperature_initial_layer_single]"
    " EXTRUDER=[nozzle_temperature_initial_layer[initial_tool]]"
    " T0_TEMP=[nozzle_temperature_initial_layer[0]]"
    " T1_TEMP=[nozzle_temperature_initial_layer[1]]"
    " T2_TEMP=[nozzle_temperature_initial_layer[2]]")
ORCA_TOOLCHANGE = (
    "M104 S[nozzle_temperature[next_extruder]] T[next_extruder]"
    " ; heat the next hotend\n"
    "T[next_extruder] ; Dragons Den tool change")
END = "PRINT_END ; heaters off, DD_STOW_HOTEND, park"

# (file, slicer, title, [(group, [(label, value, note_no or None)])],
#  [notes])
PANELS = [
    ("slicer-prusa-printer.png", "PrusaSlicer",
     "Printer Settings, Print Settings and Filament Settings", [
         ("Printer Settings › General › Capabilities", [
             ("Extruders", "3", 1),
             ("Single Extruder Multi Material", "☑ on", 2)]),
         ("Printer Settings › Single extruder MM setup", [
             ("Cooling tube position / length", "0", 3),
             ("Filament parking position", "0", 3),
             ("Extra loading distance", "0", 3),
             ("High extruder current on filament swap", "☐ off", 3)]),
         ("Print Settings › Multiple Extruders › Wipe tower", [
             ("Enable", "☐ off (or on, to prime)", 4)]),
         ("Filament Settings › Advanced (each filament)", [
             ("Number of cooling moves", "0", 5),
             ("Ramming", "disabled (no ramming lines)", 5)]),
     ], [
         "One extruder per hotend: T0..Tn. The number of hotends, the "
         "same as tool_count in dragonsnest.cfg.",
         "All hotends share one extruder stepper. Keep every hotend's "
         "nozzle diameter the same: the profile has one.",
         "These single-nozzle moves would unload / reload the filament "
         "around a tool change. Dragons Den does the dock lock moves "
         "itself: zero them.",
         "A wipe tower is optional. Without one there is no ramming; with "
         "one, use it only to prime the new hotend.",
         "Ramming and cooling moves push and pull filament at a change. "
         "Switch them off on every filament.",
     ]),
    ("slicer-prusa-gcode.png", "PrusaSlicer",
     "Printer Settings › Custom G-code", [
         ("Start G-code", [("", PRUSA_START, 1)]),
         ("End G-code", [("", END, 2)]),
         ("Tool change G-code", [("", PRUSA_TOOLCHANGE, 3)]),
     ], [
         "The first hotend and every hotend's first-layer temperature go "
         "to PRINT_START. One T<n>_TEMP per hotend: drop the ones you "
         "don't have.",
         "PRINT_END turns all hotend heaters off and docks the hotend "
         "with DD_STOW_HOTEND.",
         "Preheat the next hotend, then change to it. If the slicer also "
         "writes its own T, the second T to the same hotend does nothing.",
     ]),
    ("slicer-orca-printer.png", "OrcaSlicer",
     "Printer settings and Process settings", [
         ("Printer settings › Multimaterial › Multimaterial setup", [
             ("Extruders", "3", 1),
             ("Single Extruder Multi Material", "☑ on", 2),
             ("Manual Filament Change", "☐ OFF", 3)]),
         ("Printer settings › Multimaterial › Single extruder "
          "multi-material parameters", [
             ("Cooling tube position / length", "0", 4),
             ("Filament parking position", "0", 4),
             ("Extra loading distance", "0", 4)]),
         ("Process › Multimaterial › Prime tower", [
             ("Enable", "☐ off (or on, to prime)", 5)]),
         ("Filament › Multimaterial (each filament)", [
             ("Number of cooling moves", "0", 6),
             ("Enable filament ramming", "☐ off", 6)]),
     ], [
         "One extruder per hotend, the same as tool_count.",
         "All hotends share one extruder stepper; keep the nozzle "
         "diameters the same.",
         "Must stay off: with it, Orca skips every T command, so the "
         "hotends would never change.",
         "Single-nozzle unload / reload moves: zero them, Dragons Den "
         "does the dock lock moves.",
         "Optional; only to prime the new hotend.",
         "No ramming, no cooling moves, on every filament.",
     ]),
    ("slicer-orca-gcode.png", "OrcaSlicer",
     "Printer settings › Machine G-code", [
         ("Machine start G-code", [("", ORCA_START, 1)]),
         ("Machine end G-code", [("", END, 2)]),
         ("Change filament G-code", [("", ORCA_TOOLCHANGE, 3)]),
     ], [
         "The first hotend and every hotend's first-layer temperature go "
         "to PRINT_START. One T<n>_TEMP per hotend.",
         "PRINT_END turns all hotend heaters off and docks the hotend "
         "with DD_STOW_HOTEND.",
         "Preheat the next hotend, then change to it (T to the hotend "
         "already attached does nothing).",
     ]),
]

CSS = """
* { box-sizing: border-box; }
body { margin: 0; padding: 16px; background: #1b1d21; font: 14px/1.45 system-ui, sans-serif; color: #e8e8e8; }
.win { border: 1px solid #3a3d44; border-radius: 8px; overflow: hidden; background: #24272c; }
.bar { display: flex; align-items: center; gap: 10px; padding: 8px 12px; background: #2d3036; border-bottom: 1px solid #3a3d44; }
.bar .app { font-weight: 600; }
.bar .tag { margin-left: auto; font-size: 11px; padding: 2px 8px; border-radius: 10px; background: #43464d; color: #c9c9c9; }
.body { display: grid; grid-template-columns: 1fr 300px; }
.fields { padding: 12px 14px; }
.group { margin: 0 0 14px; }
.group h3 { margin: 0 0 6px; font-size: 13px; font-weight: 600; color: #8fc3ff; }
.row { display: grid; grid-template-columns: 220px 1fr 28px; gap: 8px; align-items: center; padding: 5px 8px;
       border-radius: 4px; background: #2a2d33; margin: 3px 0; }
.row.code { grid-template-columns: 1fr 28px; align-items: start; }
.label { color: #cfcfcf; }
.value { font-family: ui-monospace, Menlo, monospace; font-size: 12.5px; color: #fff; white-space: pre-wrap; word-break: break-word; }
.row.mark { outline: 2px solid #ff9f1a; background: #3a3124; }
.n { width: 22px; height: 22px; border-radius: 50%; background: #ff9f1a; color: #1b1d21; font-weight: 700;
     display: flex; align-items: center; justify-content: center; font-size: 12px; }
.notes { padding: 12px 14px; border-left: 1px solid #3a3d44; background: #202328; }
.notes h3 { margin: 0 0 8px; font-size: 13px; color: #ffb64d; }
.note { display: grid; grid-template-columns: 26px 1fr; gap: 6px; margin: 0 0 10px; font-size: 13px; color: #d6d6d6; }
.foot { padding: 6px 12px; font-size: 11px; color: #9a9a9a; border-top: 1px solid #3a3d44; }
"""


def render_panel(slicer, title, groups, notes):
    e = html.escape
    out = ['<div class="win"><div class="bar"><span class="app">%s</span>'
           '<span>%s</span><span class="tag">illustration</span></div>'
           '<div class="body"><div class="fields">' % (e(slicer), e(title))]
    for group, rows in groups:
        out.append('<div class="group"><h3>%s</h3>' % (e(group),))
        for label, value, n in rows:
            badge = '<span class="n">%d</span>' % n if n else '<span></span>'
            if label:
                out.append('<div class="row%s"><span class="label">%s</span>'
                           '<span class="value">%s</span>%s</div>' % (
                               ' mark' if n else '', e(label), e(value),
                               badge))
            else:
                out.append('<div class="row code%s"><span class="value">%s'
                           '</span>%s</div>' % (' mark' if n else '',
                                                 e(value), badge))
        out.append('</div>')
    out.append('</div><div class="notes"><h3>Set these</h3>')
    for i, note in enumerate(notes, 1):
        out.append('<div class="note"><span class="n">%d</span><span>%s'
                   '</span></div>' % (i, e(note)))
    out.append('</div></div><div class="foot">Dragons Den setup '
               'illustration: the page and field names of %s, not a '
               'screenshot. Names can differ slightly between versions.'
               '</div></div>' % (e(slicer),))
    return "".join(out)


def page(body):
    return ('<!doctype html><html><head><meta charset="utf-8"><style>%s'
            '</style></head><body>%s<script>window.addEventListener("load",'
            '()=>{document.documentElement.dataset.shotHeight='
            'Math.ceil(document.body.getBoundingClientRect().height)})'
            '</script></body></html>' % (CSS, body))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--chrome")
    ap.add_argument("--out", default=os.path.join(ROOT, "documentation",
                                                  "images"))
    args = ap.parse_args(argv)
    binary = find_chrome(args.chrome)
    os.makedirs(args.out, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        for name, slicer, title, groups, notes in PANELS:
            path = os.path.join(tmp, name + ".html")
            with open(path, "w", encoding="utf-8") as f:
                f.write(page(render_panel(slicer, title, groups, notes)))
            url = "file://" + path
            dom = chrome(binary, ["--window-size=%d,1200" % WIDTH,
                                  "--dump-dom", url]).stdout
            marker = 'data-shot-height="'
            if marker not in dom:
                raise SystemExit("%s: page did not render" % (name,))
            height = int(dom.split(marker, 1)[1].split('"', 1)[0])
            dest = os.path.join(args.out, name)
            chrome(binary, ["--window-size=%d,%d" % (WIDTH, height),
                            "--screenshot=%s" % (dest,), url])
            if not os.path.exists(dest):
                raise SystemExit("%s: no screenshot" % (name,))
            print("%-26s %dx%d" % (name, WIDTH, height))
    return 0


if __name__ == '__main__':
    sys.exit(main())
