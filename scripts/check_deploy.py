#!/usr/bin/env python3
"""Check why the Dragons Den entry is (not) in Mainsail's sidebar.

Mainsail has no custom JavaScript hook. Its sidebar links come only from
<config>/.theme/navi.json, which it finds through Moonraker's listing of
config/.theme when the page loads, and each link can be hidden in Mainsail's
Settings -> Navigation. This script checks every link in that chain on the
printer (run it there, as the printer user):

  files    .theme/navi.json + custom.css, dragons-den/dragonsnest.cfg,
           the printer.cfg include, [dragons_den] in moonraker.conf,
           the Klipper / Moonraker symlinks
  http     what Mainsail sees through Moonraker: the .theme listing,
           navi.json itself, the panel page, the Navigation settings

Usage:
  check_deploy.py [-c config_dir] [-k klipper_dir] [-m moonraker_dir]
                  [-u moonraker_url] [--offline]
Exit status 1 when a check fails.
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

PANEL_HREF = "/server/dragons_den/panel"
TITLE = "Dragons Den"
CSS_MARKER = "dragons_den (managed by dd-plugin install.sh)"
INCLUDE = "[include dragons-den/dragonsnest.cfg]"

OK, WARN, FAIL = "ok", "warn", "FAIL"


class Report:
    def __init__(self):
        self.items = []

    def add(self, status, name, detail="", fix=""):
        self.items.append((status, name, detail, fix))

    @property
    def failed(self):
        return any(s == FAIL for s, _, _, _ in self.items)

    def text(self):
        out = []
        for status, name, detail, fix in self.items:
            line = "[%-4s] %s" % (status, name)
            if detail:
                line += ": " + detail
            out.append(line)
            if fix and status != OK:
                out.append("       fix: " + fix)
        return "\n".join(out)


def find_entry(navi):
    """Our entry in a parsed navi.json, or an error string."""
    if not isinstance(navi, list):
        return None, "navi.json must be a JSON list"
    for e in navi:
        if isinstance(e, dict) and e.get('href') == PANEL_HREF:
            if not e.get('title'):
                return None, "the Dragons Den entry has no title"
            icon = e.get('icon', '')
            if icon and not re.match(r"^\s*[Mm]\s*-?[\d.]", icon):
                return None, "the icon must be an SVG path (\"M...\")"
            return e, None
    return None, "no entry with href %s" % (PANEL_HREF,)


def check_files(rep, config, klipper=None, moonraker=None):
    if not os.path.isdir(config):
        rep.add(FAIL, "config folder", config + " not found",
                "pass the folder Moonraker serves as 'config' with -c")
        return
    theme = os.path.join(config, ".theme")
    navi_path = os.path.join(theme, "navi.json")
    if not os.path.exists(navi_path):
        rep.add(FAIL, ".theme/navi.json", "missing",
                "run install.sh (without -s)")
    else:
        try:
            with open(navi_path, encoding='utf-8') as f:
                navi = json.load(f)
        except ValueError as e:
            rep.add(FAIL, ".theme/navi.json", "invalid JSON (%s); Mainsail"
                    " then shows none of its links" % (e,),
                    "fix the file by hand, then rerun install.sh")
        else:
            entry, err = find_entry(navi)
            if err:
                rep.add(FAIL, ".theme/navi.json", err, "run install.sh")
            else:
                rep.add(OK, ".theme/navi.json",
                        "'%s' -> %s" % (entry['title'], entry['href']))
    css = os.path.join(theme, "custom.css")
    try:
        with open(css, encoding='utf-8') as f:
            has_css = CSS_MARKER in f.read()
    except (IOError, OSError):
        has_css = False
    rep.add(OK if has_css else WARN, ".theme/custom.css",
            "Dragons Den styles " + ("present" if has_css else "missing"),
            "run install.sh (optional: only styles the entry)")
    bg = os.path.join(theme, "dragons-den-bg.png")
    rep.add(OK if os.path.exists(bg) else WARN, ".theme/dragons-den-bg.png",
            "panel background " + ("present" if os.path.exists(bg)
                                   else "missing"),
            "run install.sh (optional: only the panel background)")
    nest = os.path.join(config, "dragons-den", "dragonsnest.cfg")
    rep.add(OK if os.path.exists(nest) else FAIL, "dragons-den/dragonsnest.cfg",
            "present" if os.path.exists(nest) else "missing",
            "run install.sh")
    printer_cfg = os.path.join(config, "printer.cfg")
    try:
        with open(printer_cfg, encoding='utf-8') as f:
            included = INCLUDE in f.read()
    except (IOError, OSError):
        included = None
    if included is not None:
        rep.add(OK if included else WARN, "printer.cfg include",
                "present" if included else INCLUDE + " not found",
                "add %s to printer.cfg" % (INCLUDE,))
    mconf = os.path.join(config, "moonraker.conf")
    try:
        with open(mconf, encoding='utf-8') as f:
            has_comp = any(l.strip() == "[dragons_den]" for l in f)
    except (IOError, OSError):
        has_comp = None
    if has_comp is not None:
        managed = _managed_services(mconf)
        if managed is None:
            rep.add(WARN, "moonraker.conf [update_manager dragons_den]",
                    "missing: no updates through Moonraker",
                    "run install.sh, or add the block from the docs")
        else:
            good = {'klipper', 'moonraker'} <= set(managed)
            rep.add(OK if good else WARN,
                    "moonraker.conf [update_manager dragons_den]",
                    "managed_services: %s" % (" ".join(managed) or "none",),
                    "set managed_services: klipper moonraker")
        rep.add(OK if has_comp else FAIL, "moonraker.conf [dragons_den]",
                "present" if has_comp else "missing: the sidebar link opens"
                " a 404 without it",
                "add a [dragons_den] section to moonraker.conf and restart"
                " moonraker")
    for root, rel in ((klipper, "klippy/extras/dragons_den.py"),
                      (klipper, "klippy/extras/dd_tool.py"),
                      (moonraker, "moonraker/components/dragons_den.py")):
        if not root:
            continue
        path = os.path.join(root, rel)
        good = os.path.exists(path)     # follows the symlink
        rep.add(OK if good else FAIL, rel,
                "linked" if good else "missing or broken link",
                "run install.sh")


def _managed_services(path):
    """managed_services of [update_manager dragons_den]; None if absent."""
    section, found = None, None
    with open(path, encoding='utf-8') as f:
        for line in f:
            text = line.split('#', 1)[0].strip()
            if text.startswith('['):
                section = text
                if text == "[update_manager dragons_den]":
                    found = []
                continue
            if section == "[update_manager dragons_den]" and \
                    text.startswith("managed_services"):
                found = text.split(':', 1)[1].split()
    return found


def _get(url, timeout=5):
    """(status, body bytes); status None when unreachable."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError) as e:
        return None, str(e).encode()


def _json(body):
    try:
        data = json.loads(body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return None
    return data.get('result', data) if isinstance(data, dict) else data


def check_http(rep, base, get=_get):
    base = base.rstrip('/')
    status, body = get(base + "/server/info")
    if status != 200:
        rep.add(FAIL, "Moonraker", "%s unreachable (%s)" % (
            base, status or body.decode(errors='replace')),
            "check the URL (-u) and that moonraker is running")
        return
    rep.add(OK, "Moonraker", base)
    # Mainsail finds navi.json in this listing, not by fetching it blindly
    status, body = get(base + "/server/files/directory?path=config/.theme")
    listing = _json(body) if status == 200 else None
    names = [f.get('filename') for f in (listing or {}).get('files', [])]
    if "navi.json" in names:
        rep.add(OK, "Moonraker lists config/.theme/navi.json")
    else:
        rep.add(FAIL, "Moonraker lists config/.theme/navi.json",
                "not listed (HTTP %s)" % (status,),
                "make sure .theme/ is inside the folder Moonraker serves as"
                " 'config' (see [file_manager] / the -c folder)")
    status, body = get(base + "/server/files/config/.theme/navi.json")
    navi = _json(body) if status == 200 else None
    entry, err = find_entry(navi) if navi is not None else (
        None, "HTTP %s" % (status,))
    rep.add(OK if entry else FAIL, "navi.json served",
            "'%s'" % (entry['title'],) if entry else err, "run install.sh")
    status, body = get(base + PANEL_HREF)
    good = status == 200 and TITLE.encode() in body
    rep.add(OK if good else FAIL, "panel page " + PANEL_HREF,
            "served" if good else "HTTP %s" % (status,),
            "add [dragons_den] to moonraker.conf, run install.sh, restart"
            " moonraker")
    status, body = get(base + "/server/database/item?namespace=mainsail"
                       "&key=navigation")
    data = _json(body) if status == 200 else None
    value = (data or {}).get('value', data) if isinstance(data, dict) else data
    entries = value.get('entries', []) if isinstance(value, dict) else (
        value if isinstance(value, list) else [])
    hidden = [e for e in entries if isinstance(e, dict)
              and e.get('title') == TITLE and e.get('visible') is False]
    if hidden:
        rep.add(FAIL, "Mainsail navigation settings",
                "Dragons Den is switched off",
                "Mainsail -> Settings -> Navigation: switch Dragons Den on")
    else:
        rep.add(OK, "Mainsail navigation settings", "not hidden")


def main(argv=None):
    home = os.path.expanduser("~")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument('-c', '--config',
                    default=os.path.join(home, "printer_data", "config"))
    ap.add_argument('-k', '--klipper', default=os.path.join(home, "klipper"))
    ap.add_argument('-m', '--moonraker',
                    default=os.path.join(home, "moonraker"))
    ap.add_argument('-u', '--url', default="http://localhost:7125")
    ap.add_argument('--offline', action='store_true',
                    help="files only, no HTTP checks")
    args = ap.parse_args(argv)
    rep = Report()
    check_files(rep, args.config, args.klipper if os.path.isdir(
        args.klipper) else None, args.moonraker if os.path.isdir(
        args.moonraker) else None)
    if not args.offline:
        check_http(rep, args.url)
    print(rep.text())
    if rep.failed:
        print("\nFix the FAIL lines above.")
    else:
        print("\nAll set. Reload Mainsail (Ctrl+Shift+R): it reads navi.json"
              " only when the page loads.")
    return 1 if rep.failed else 0


if __name__ == '__main__':
    sys.exit(main())
