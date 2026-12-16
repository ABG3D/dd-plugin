"""Sidebar entry deployment: scripts/check_deploy.py, install.sh -v and the
panel's JavaScript."""
import importlib.util
import json
import os
import re
import shutil
import subprocess

import pytest

from test_panel import ROOT, run_install

spec = importlib.util.spec_from_file_location(
    "check_deploy", os.path.join(ROOT, "scripts", "check_deploy.py"))
check_deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_deploy)


def statuses(rep):
    return {name: status for status, name, _, _ in rep.items}


def installed(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (config / "printer.cfg").write_text(
        "[include dragons-den/dragonsnest.cfg]\n")
    (config / "moonraker.conf").write_text("[server]\n\n[dragons_den]\n")
    klipper = tmp_path / "klipper"
    (klipper / "klippy" / "extras").mkdir(parents=True)
    args = ["bash", os.path.join(ROOT, "install.sh"), "-n",
            "-k", str(klipper), "-m", str(tmp_path / "no-moonraker"),
            "-c", str(config)]
    out = subprocess.run(args, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return config, klipper, out


def test_repo_navi_entry_is_what_mainsail_reads():
    with open(os.path.join(ROOT, "mainsail", "navi.json")) as f:
        navi = json.load(f)
    entry, err = check_deploy.find_entry(navi)
    assert err is None
    # Mainsail's NaviPoint: title, href, target, icon (SVG path), position
    assert set(entry) <= {'title', 'href', 'target', 'icon', 'position'}
    assert entry['icon'].startswith('M')


def test_files_check_missing_background_warns(tmp_path):
    config, klipper, _ = installed(tmp_path)
    (config / ".theme" / "dragons-den-bg.png").unlink()
    rep = check_deploy.Report()
    check_deploy.check_files(rep, str(config), str(klipper))
    assert statuses(rep)['.theme/dragons-den-bg.png'] == 'warn'
    assert not rep.failed


def test_files_check_after_install(tmp_path):
    config, klipper, out = installed(tmp_path)
    rep = check_deploy.Report()
    check_deploy.check_files(rep, str(config), str(klipper))
    assert not rep.failed, rep.text()
    st = statuses(rep)
    assert st['.theme/navi.json'] == 'ok'
    assert st['.theme/custom.css'] == 'ok'
    assert st['.theme/dragons-den-bg.png'] == 'ok'
    assert st['moonraker.conf [dragons_den]'] == 'ok'
    assert st['klippy/extras/dd_tool.py'] == 'ok'
    # install.sh runs the file check and points at -v
    assert "Deployment check (files):" in out.stdout
    assert "-v" in out.stdout


@pytest.mark.parametrize("navi, problem", [
    ("{not json", "invalid JSON"),
    ('{"title": "x"}', "must be a JSON list"),
    ('[{"title": "Other", "href": "/x"}]', "no entry with href"),
    ('[{"title": "Dragons Den", "href": "/server/dragons_den/panel",'
     ' "icon": "mdi-printer"}]', "SVG path"),
])
def test_files_check_finds_bad_navi(tmp_path, navi, problem):
    config, klipper, _ = installed(tmp_path)
    (config / ".theme" / "navi.json").write_text(navi)
    rep = check_deploy.Report()
    check_deploy.check_files(rep, str(config), str(klipper))
    assert rep.failed and problem in rep.text()


def test_files_check_missing_pieces(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (config / "moonraker.conf").write_text("[server]\n")
    rep = check_deploy.Report()
    check_deploy.check_files(rep, str(config), str(tmp_path / "klipper"))
    st = statuses(rep)
    assert st['.theme/navi.json'] == 'FAIL'
    assert st['moonraker.conf [dragons_den]'] == 'FAIL'
    assert st['klippy/extras/dragons_den.py'] == 'FAIL'
    assert "run install.sh" in rep.text()


def fake_moonraker(navi=None, listed=True, panel=True, nav_db=None,
                   down=False):
    navi = navi if navi is not None else json.load(
        open(os.path.join(ROOT, "mainsail", "navi.json")))

    def get(url):
        if down:
            return None, b"Connection refused"
        path = url.split("7125", 1)[1]
        if path == "/server/info":
            return 200, b'{"result": {}}'
        if path.startswith("/server/files/directory"):
            files = [{"filename": "custom.css"}] + (
                [{"filename": "navi.json"}] if listed else [])
            return 200, json.dumps({"result": {"files": files}}).encode()
        if path == "/server/files/config/.theme/navi.json":
            return 200, json.dumps(navi).encode()
        if path == "/server/dragons_den/panel":
            return (200, b"<title>Dragons Den</title>") if panel else (
                404, b"{}")
        if path.startswith("/server/database/item"):
            if nav_db is None:
                return 404, b'{"error": {"code": 404}}'
            return 200, json.dumps({"result": {"value": nav_db}}).encode()
        return 404, b"{}"
    return get


def run_http(**kw):
    rep = check_deploy.Report()
    check_deploy.check_http(rep, "http://localhost:7125",
                            get=fake_moonraker(**kw))
    return rep


def test_http_all_good():
    rep = run_http(nav_db={"entries": [
        {"type": "link", "title": "Dragons Den", "visible": True}]})
    assert not rep.failed, rep.text()


@pytest.mark.parametrize("kw, name, fix", [
    ({'listed': False}, "Moonraker lists config/.theme/navi.json",
     "folder Moonraker serves"),
    ({'panel': False}, "panel page /server/dragons_den/panel",
     "moonraker.conf"),
    ({'nav_db': {"entries": [{"type": "link", "title": "Dragons Den",
                              "position": 45, "visible": False}]}},
     "Mainsail navigation settings", "Settings -> Navigation"),
    ({'navi': []}, "navi.json served", "install.sh"),
    ({'down': True}, "Moonraker", "check the URL"),
])
def test_http_failures_are_explained(kw, name, fix):
    rep = run_http(**kw)
    st = statuses(rep)
    assert st[name] == 'FAIL', rep.text()
    assert fix in rep.text()


def test_install_verify_flag(tmp_path):
    config, klipper, _ = installed(tmp_path)
    args = ["bash", os.path.join(ROOT, "install.sh"), "-v",
            "-k", str(klipper), "-m", str(tmp_path / "no-moonraker"),
            "-c", str(config)]
    out = subprocess.run(args, capture_output=True, text=True)
    # No Moonraker here: the HTTP part fails and says so
    assert out.returncode == 1
    assert "[ok  ] .theme/navi.json" in out.stdout
    assert "[FAIL] Moonraker" in out.stdout


def page_scripts(name):
    html = open(os.path.join(ROOT, "moonraker", name)).read()
    return re.findall(r"<script>(.*?)</script>", html, re.S)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("name", ["dragons_den_panel.html",
                                  "dragons_den_camera.html"])
def test_page_javascript_syntax(tmp_path, name):
    for i, script in enumerate(page_scripts(name)):
        path = tmp_path / ("%s.%d.js" % (name, i))
        path.write_text(script)
        out = subprocess.run(["node", "--check", str(path)],
                             capture_output=True, text=True)
        assert out.returncode == 0, out.stderr


def test_install_adds_moonraker_update_manager(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (config / "moonraker.conf").write_text("[server]\nhost: 0.0.0.0\n")
    out = run_install(tmp_path, config)
    conf = (config / "moonraker.conf").read_text()
    assert conf.startswith("[server]\nhost: 0.0.0.0\n")
    assert "\n[dragons_den]\n" in conf
    block = conf.split("[update_manager dragons_den]", 1)[1]
    assert "type: git_repo" in block
    assert "path: %s" % (ROOT,) in block
    assert "managed_services: klipper moonraker" in block
    assert (config / "moonraker.conf.dd-backup").read_text() == \
        "[server]\nhost: 0.0.0.0\n"
    assert "Added Dragons Den sections" in out.stdout
    # Idempotent
    run_install(tmp_path, config)
    again = (config / "moonraker.conf").read_text()
    assert again == conf
    rep = check_deploy.Report()
    check_deploy.check_files(rep, str(config))
    assert statuses(rep)["moonraker.conf [update_manager dragons_den]"] == \
        'ok'


def test_install_warns_about_unmanaged_update_block(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    text = ("[dragons_den]\n\n[update_manager dragons_den]\ntype: git_repo\n"
            "path: ~/dd-plugin\n")
    (config / "moonraker.conf").write_text(text)
    out = run_install(tmp_path, config)
    assert (config / "moonraker.conf").read_text() == text   # untouched
    assert "managed_services: klipper moonraker" in out.stdout
    rep = check_deploy.Report()
    check_deploy.check_files(rep, str(config))
    assert statuses(rep)["moonraker.conf [update_manager dragons_den]"] == \
        'warn'


def _slug(heading):
    """GitHub's heading anchor"""
    s = heading.strip().lower()
    s = re.sub(r"[^\w\- ]", "", s)
    return s.replace(" ", "-")


@pytest.mark.parametrize("doc", ["README.md", "documentation/README.md"])
def test_docs_images_and_anchors_resolve(doc):
    path = os.path.join(ROOT, doc)
    text = open(path).read()
    base = os.path.dirname(path)
    for img in re.findall(r"!\[[^\]]*\]\(([^)]+)\)", text):
        assert os.path.exists(os.path.join(base, img)), img
    for target in re.findall(r"\]\(([^)#]*)#([^)]+)\)", text):
        file_part, anchor = target
        other = os.path.join(base, file_part) if file_part else path
        heads = re.findall(r"^#+ (.+)$", open(other).read(), re.M)
        assert anchor in {_slug(h) for h in heads}, (doc, anchor)


def test_root_readme_is_lean():
    text = open(os.path.join(ROOT, "README.md")).read()
    heads = re.findall(r"^## (.+)$", text, re.M)
    assert heads == ["How a tool change works", "Installation",
                     "Configuration", "License"]
    assert "documentation/README.md" in text


def test_documentation_labels_config_as_examples():
    text = open(os.path.join(ROOT, "documentation", "README.md")).read()
    blocks = re.findall(r"```ini\n(.*?)```", text, re.S)
    assert blocks
    for block in blocks:
        assert "EXAMPLE" in block or "example" in block, block[:80]
    assert "All configuration snippets on this page are examples" in text
    for heading in ("Shared extruder configuration", "What changes with a "
                    "hotend", "Toolhead and dock sensors", "Updates through "
                    "Moonraker", "Mainsail panel guide",
                    "Troubleshooting and common errors"):
        assert "## " + heading in text


######################################################################
# Slicer guide: illustrations and macro examples
######################################################################

def _doc():
    with open(os.path.join(ROOT, "documentation", "README.md"),
              encoding='utf-8') as f:
        return f.read()


def test_slicer_illustrations_match_the_docs():
    """The G-code shown in the slicer pictures is the G-code in the guide"""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "slicer_illustrations",
        os.path.join(ROOT, "scripts", "slicer_illustrations.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    doc = _doc()
    for text in (mod.PRUSA_START, mod.ORCA_START, mod.END):
        assert text in doc, text
    for text in (mod.PRUSA_TOOLCHANGE, mod.ORCA_TOOLCHANGE):
        for line in text.splitlines():
            assert line in doc, line
    for name, *_ in mod.PANELS:
        assert "images/%s" % (name,) in doc
        assert os.path.exists(os.path.join(ROOT, "documentation", "images",
                                           name))
    # Orca's manual filament change would drop every T command
    assert "Manual Filament Change off" in doc


def _macro(doc, name):
    start = doc.index("[gcode_macro %s]" % (name,))
    block = doc[start:doc.index("```", start)]
    return block.split("gcode:\n", 1)[1]


class _Obj(dict):
    __getattr__ = dict.__getitem__


def _render(template, params, homed="xyz", settings=None):
    jinja2 = pytest.importorskip("jinja2")
    # Klipper's gcode_macro environment: {% %} statements, { } expressions
    env = jinja2.Environment('{%', '%}', '{', '}')
    printer = {
        'toolhead': _Obj(homed_axes=homed,
                         position=_Obj(x=150., y=150., z=12.),
                         axis_maximum=_Obj(x=300., y=300., z=250.)),
        'dragons_den': _Obj(tool_count=3),
        'configfile': _Obj(settings=settings or {}),
    }
    out = env.from_string(template).render(params=params, printer=printer)
    return [l.split(';')[0].strip() for l in out.splitlines()
            if l.split(';')[0].strip() and not l.strip().startswith('#')]


def test_print_start_example_renders():
    lines = _render(_macro(_doc(), "PRINT_START"),
                    {'TOOL': '1', 'BED': '100', 'EXTRUDER': '250',
                     'T0_TEMP': '240', 'T1_TEMP': '250', 'T2_TEMP': '20'},
                    homed="", settings={'quad_gantry_level': {}})
    assert lines[:2] == ["M140 S100.0", "DD_SET_TEMP TOOL=1 TEMP=250.0"]
    assert lines.index("G28") < lines.index("QUAD_GANTRY_LEVEL") < \
        lines.index("G28 Z")
    assert "DD_SET_TEMP TOOL=0 TEMP=200.0" in lines   # other hotend warm
    assert "DD_SET_TEMP TOOL=2 TEMP=0" in lines       # never negative
    assert lines.index("T1") < lines.index("M109 S250.0 T1")
    assert "G1 X20 Y290.0 Z0.3 F6000" in lines        # purge at the rear


def test_print_end_example_renders():
    lines = _render(_macro(_doc(), "PRINT_END"), {})
    assert lines[:4] == ["G91", "G1 E-2 F2400", "G90", "G1 Z22.0 F600"]
    offs = ["DD_SET_TEMP TOOL=%d TEMP=0" % i for i in range(3)]
    assert lines[4:7] == offs
    assert lines.index("M140 S0") < lines.index("DD_STOW_HOTEND")
