from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest

from buildtools.manual_screenshots import SCREEN_NAMES, THEME_IDS, verify_manifest
from protobench import lazy
from protobench.application.frame_engine import resolve_and_build
from protobench.domain.formats.project import Projection
from protobench.domain.model.experiment_preflight import BoundProtocol, preflight
from protobench.domain.program.runner import (
    CleanupVerdict,
    DryRunDriver,
    RunOutcome,
)
from protobench.infrastructure.formats import Codec, ExperimentCodec

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
MANUAL_DIR = ROOT / "docs" / "manual"
RU_PATH = MANUAL_DIR / "ru.md"
EN_PATH = MANUAL_DIR / "en.md"
INDEX_PATH = MANUAL_DIR / "README.md"
ROOT_README = ROOT / "README.md"
SHOTS_DIR = MANUAL_DIR / "screenshots"
MANIFEST_PATH = SHOTS_DIR / "manifest.json"
LOCALES_DIR = ROOT / "src" / "protobench" / "resources" / "locales"

# The reference images and digest are pinned to the build that produced them.
CAPTURED_THEMES = (
    "light",
    "dark",
    "ocean",
    "forest",
    "graphite",
    "nord",
    "sepia",
    "dusk",
    "sunrise",
)
EXPECTED_BUILD_SHA = "c865be572f2463e61be17543389b31f8f7128120"
EXPECTED_DIGEST = "822024f11231168f998d1bb4b1f2ac8721d9c218aeaab81a2ff3024227d9234b"
MAX_COMMITTED_BYTES = 30_000_000

CHAPTER_IDS = (
    "sec-intro",
    "sec-editions",
    "sec-connections",
    "sec-protocol-editor",
    "sec-simulator",
    "sec-programs",
    "sec-plots",
    "sec-export",
    "sec-settings",
    "sec-troubleshooting",
    "sec-appendices",
)

CURATED_LABEL_KEYS: tuple[str, ...] = tuple(
    """
    menu.file menu.edit menu.view menu.session menu.settings menu.help menu.theme menu.language
    action.file_new_session action.file_close_session action.file_exit action.edit_undo
    action.edit_redo action.view_full_screen action.session_rename action.session_next
    action.session_previous action.session_go_9 action.settings_open action.settings_keys
    action.settings_export_profile action.settings_import_profile action.settings_reset_profile
    action.help_licences action.help_about action.file_open_protocol action.file_save
    action.file_save_as action.file_import_protocol action.file_export_protocol
    action.view_layout_terminal action.view_layout_protocol action.view_layout_measure
    action.view_reset_layout action.view_exchange action.view_connection_panel
    action.session_connect action.session_disconnect action.session_reconnect
    action.session_profiles action.session_devices action.program_run action.program_pause
    action.program_stop action.program_step common.ok common.cancel common.close
    common.not_implemented start.title start.example_button start.language start.theme
    catalog.title catalog.category catalog.all catalog.program catalog.no_program catalog.apply
    theme.light theme.dark theme.ocean theme.forest theme.graphite theme.nord theme.sepia
    theme.dusk theme.sunrise theme.lagoon theme.system settings.title settings.page.view
    settings.page.language settings.page.keys settings.page.profile settings.page.behaviour
    settings.view.theme settings.language.title settings.behaviour.confirm_exit
    settings.behaviour.restore_sessions library.create_copy library.reference_title
    library.programs_button library.programs_title library.open_program_copy
    library.create_my_copies keys.search keys.reset_all keys.remove keys.reset keys.reassign
    keys.recorder keys.column.action keys.column.keys keys.column.default licences.title
    licences.search licences.full_text licences.copy licences.field.licence
    licences.field.version licences.group.program licences.group.qt licences.group.runtime
    licences.group.system licences.group.icons licences.group.build monitor.start monitor.stop
    monitor.open_folder monitor.fmt.jsonl monitor.fmt.txt monitor.fmt.csv monitor.fmt.bin
    monitor.fmt.pcapng monitor.layouts monitor.new_layout monitor.apply_layout
    monitor.update_layout monitor.layout_name exchange.decode exchange.pause exchange.clear
    exchange.collapse exchange.detail.title exchange.detail.hint exchange.detail.copy
    terminal.quick terminal.send terminal.line terminal.mode.hex terminal.mode.text
    terminal.mode.command terminal.repeat.every terminal.repeat.start terminal.repeat.stop
    connection.title connection.type connection.type_none connection.device connection.canonical
    connection.about connection.details connection.basic connection.connect
    connection.disconnect connection.kind.serial connection.kind.tcp_client
    connection.kind.tcp_server connection.kind.udp connection.kind.ethernet connection.kind.usb
    connection.kind.hid connection.serial.baud connection.serial.data_bits
    connection.serial.parity connection.serial.stop_bits connection.serial.flow
    connection.group.lines connection.group.timeouts connection.group.buffers
    connection.group.rs485 connection.group.access connection.network.bind_host
    connection.network.remote_host connection.network.remote_port
    connection.network.auto_reconnect connection.network.tls_enabled
    connection.network.tls_verify connection.network.tls_ca_path connection.network.tls_password
    connection.flow.none connection.flow.rts_cts connection.flow.dsr_dtr
    connection.flow.xon_xoff connection.parity.none connection.parity.even connection.parity.odd
    connection.parity.mark connection.parity.space editor.name editor.description editor.author
    editor.version editor.device editor.byte_order editor.encoding editor.framing editor.layout
    editor.receive editor.escaping editor.rules editor.tables editor.variants editor.channels
    editor.link editor.keepalive editor.profile editor.library editor.new editor.params
    editor.example editor.response editor.keep blocks.kind.const blocks.kind.raw
    blocks.kind.field blocks.kind.address blocks.kind.code blocks.kind.payload
    blocks.kind.length blocks.kind.checksum blocks.kind.bits blocks.action.add
    blocks.action.remove blocks.action.split blocks.action.merge blocks.action.to_raw
    blocks.action.reset blocks.action.detach blocks.stage.fields blocks.stage.length_crc
    blocks.stage.escaping blocks.stage.wire blocks.direction.request blocks.direction.response
    blocks.scope.label blocks.scope.command blocks.field.from blocks.field.to
    blocks.field.algorithm programs.run programs.pause programs.stop programs.step
    programs.dry_run programs.follow programs.add_step programs.steps programs.props.title
    programs.kind.send programs.kind.wait programs.kind.loop programs.kind.if programs.kind.set
    programs.kind.record programs.kind.prompt programs.kind.log programs.kind.parallel
    programs.kind.settle programs.kind.wait_frame programs.onerror.inherit
    programs.onerror.retry programs.onerror.skip programs.onerror.hold programs.onerror.stop
    programs.policy.label programs.hold.title programs.hold.retry programs.hold.skip
    programs.hold.stop programs.hold.reconnect programs.hold.rebind_retry programs.cleanup.title
    programs.cleanup.ack programs.cleanup.abandon programs.bind.title programs.variables
    programs.open_file programs.save_file programs.save_as programs.emergency
    programs.remove_step programs.move_up programs.move_down programs.bind.compat.ok
    programs.bind.compat.unbound programs.bind.compat.missing plots.add plots.export
    plots.cursor plots.settings plots.follow plots.sec_title plots.sec_axes plots.sec_grid
    plots.sec_fonts plots.sec_signals plots.sec_legend plots.sec_view plots.sec_template
    plots.bg_print plots.bg_screen plots.color_auto plots.lbl_curve plots.lbl_curve_color
    plots.lbl_curve_width plots.lbl_curve_style plots.lbl_curve_marker plots.lbl_curve_end_label
    plots.lbl_curve_visible plots.lbl_curve_axis plots.axis_left plots.axis_right
    plots.style_solid plots.style_dash plots.style_dot plots.style_dash_dot plots.marker_none
    plots.marker_o plots.scale_linear plots.scale_log plots.range_auto plots.range_fixed
    plots.range_follow plots.template_save plots.template_load plots.template_save_file
    plots.template_load_file plots.lbl_saved_templates plots.export_dialog_title
    plots.export_image_tab plots.export_data_tab plots.export_template_tab
    plots.export_format_label plots.export_data_format_label plots.export_delimiter_label
    plots.export_bom plots.export_layout_label plots.export_value_times
    plots.export_base_series_label plots.export_method_label plots.export_submit
    plots.export_open_folder plots.export_folder_bundle usb.field.configuration
    usb.field.interface usb.field.alternate usb.field.endpoint_out usb.field.endpoint_in
    usb.field.transfer usb.field.timeout_ms usb.field.max_packet usb.field.detach
    usb.field.report usb.field.report_id usb.field.report_length usb.mode.bulk
    usb.mode.interrupt usb.mode.control usb.mode.output usb.mode.input usb.mode.feature
    usb.get_feature usb.send_control ethernet.field.destination ethernet.field.source
    ethernet.field.ether_type ethernet.field.vlan ethernet.field.vlan_id ethernet.field.priority
    ethernet.field.filter_type ethernet.field.receive_source ethernet.field.promiscuous
    ethernet.field.padding ethernet.field.bpf
    """.split()
)

LOCALE_KEY_PREFIXES: tuple[str, ...] = (
    "action.",
    "blocks.",
    "editor.",
    "exchange.",
    "keys.",
    "library.",
    "licences.",
    "menu.",
    "monitor.",
    "plots.",
    "programs.",
    "terminal.",
    "theme.",
    "network.error.",
    "network.capability.",
    "serial.error.",
    "serial.capability.",
    "channel.error.",
    "channel.state.",
    "usb.error.",
    "usb.field.",
    "usb.mode.",
    "ethernet.error.",
    "ethernet.field.",
    "program.error.",
    "program.hold.",
    "program.cleanup.",
    "experiment.",
    "expr.error.",
    "receive.error.",
    "checksum.error.",
    "escape.error.",
    "frame.error.",
    "journal.error.",
    "journal.recovery.",
)

DASH_EM = "\u2014"
DASH_EN = "\u2013"
YO_LOWER = "\u0451"
YO_UPPER = "\u0401"
PRIVATE_TOKENS = (
    "cap" + "el",
    "pan" + "orama",
    "pi" + "ton",
    "fluo" + "rat",
    "lum" + "ex-",
    "wuf" + "eng",
    "as8" + "10",
    "ht4" + "000",
    "las" + "3620",
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _flat_leaves(data: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}

    def walk(node: dict[str, Any], prefix: str) -> None:
        for key, value in node.items():
            full = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(value, dict):
                walk(value, full)
            else:
                out[full] = str(value)

    walk(data, "")
    return out


def _resolve_locale_node(node: Any, segs: list[str]) -> bool:
    if not isinstance(node, dict) or not segs:
        return False
    mapping = node
    joined = ".".join(segs)
    if joined in mapping:
        val = mapping[joined]
        return isinstance(val, str) or (isinstance(val, dict) and bool(val))
    for i in range(1, len(segs) + 1):
        head = ".".join(segs[:i])
        child = mapping.get(head)
        if isinstance(child, dict) and _resolve_locale_node(child, segs[i:]):
            return True
    return False


def _prose_lines(text: str) -> list[str]:
    out: list[str] = []
    in_code = False
    for line in text.splitlines():
        if line.startswith("```"):
            in_code = not in_code
            continue
        if not in_code:
            out.append(line)
    return out


def _heading_signature(text: str) -> list[tuple[int, str]]:
    sig: list[tuple[int, str]] = []
    for line in _prose_lines(text):
        m = re.match(r"^(#{1,4})\s+(.+)$", line)
        if not m:
            continue
        level = len(m.group(1))
        title = m.group(2).strip()
        num = re.match(r"^(\d+(?:\.\d+)*)\b", title)
        if num:
            key = num.group(1)
        elif level == 1:
            key = "title"
        else:
            key = "contents"
        sig.append((level, key))
    return sig


def _anchors(text: str) -> list[str]:
    out: list[str] = []
    for line in _prose_lines(text):
        m = re.match(r'^<a id="([^"]+)"></a>$', line.strip())
        if m:
            out.append(m.group(1))
    return out


def _anchor_order_mode(text: str) -> list[str]:
    lines = text.splitlines()
    modes: list[str] = []
    for i, line in enumerate(lines):
        if not line.startswith('<a id="'):
            continue
        prev = next(lines[j] for j in range(i - 1, -1, -1) if lines[j].strip())
        nxt = next(lines[j] for j in range(i + 1, len(lines)) if lines[j].strip())
        if prev.startswith("### "):
            modes.append("after_h3")
        elif nxt.startswith("## "):
            modes.append("before_h2")
        else:
            modes.append("other")
    return modes


def _extract_json_after_anchor(text: str, anchor_id: str) -> Any:
    marker = f'<a id="{anchor_id}"></a>'
    pos = text.index(marker)
    rest = text[pos + len(marker) :]
    m = re.search(r"```json\s*\n(.*?)```", rest, flags=re.S)
    assert m is not None, anchor_id
    return json.loads(m.group(1))


def test_manual_files_exist_and_are_substantial() -> None:
    for path in (RU_PATH, EN_PATH, INDEX_PATH):
        assert path.is_file(), path
    ru, en, idx = _read(RU_PATH), _read(EN_PATH), _read(INDEX_PATH)
    assert len(ru.splitlines()) > 1500 and len(en.splitlines()) > 1500
    assert len(ru) > 300_000 and len(en) > 300_000
    assert len(ru.split()) > 20_000 and len(en.split()) > 20_000
    assert len(idx) > 1500 and "[ru.md](ru.md)" in idx and "[en.md](en.md)" in idx

    for lang_text, lang in ((ru, "ru"), (en, "en")):
        for num in range(1, 12):
            assert re.search(rf"(?m)^## {num}\. ", lang_text), (lang, num)
        for cid in CHAPTER_IDS:
            assert f'<a id="{cid}"></a>' in lang_text
        assert "](en.md)" in ru if lang == "ru" else "](ru.md)" in en

    root_readme = _read(ROOT_README)
    assert "docs/manual/ru.md" in root_readme and "docs/manual/en.md" in root_readme


def test_chapters_are_non_trivial_and_linked_in_toc() -> None:
    for path in (RU_PATH, EN_PATH):
        text = _read(path)
        anchors = _anchors(text)
        for cid in CHAPTER_IDS:
            start = text.index(f'<a id="{cid}"></a>')
            later = [text.find(f'<a id="{c}"></a>', start + 1) for c in CHAPTER_IDS]
            ends = [p for p in later if p > start]
            end = min(ends) if ends else len(text)
            body = text[start:end]
            assert len(body) > 10_000, (path.name, cid)
            assert body.count("### ") >= 3, (path.name, cid)
        links = set(re.findall(r"\]\(#([^)]+)\)", text))
        assert links <= set(anchors), sorted(links - set(anchors))
        assert len(links) >= 79


def test_heading_anchor_parity_and_placement() -> None:
    ru, en = _read(RU_PATH), _read(EN_PATH)
    rh, eh = _heading_signature(ru), _heading_signature(en)
    assert len(rh) == 81 and rh == eh
    ra, ea = _anchors(ru), _anchors(en)
    assert len(ra) == 80 and len(set(ra)) == 80 and ra == ea
    assert _anchor_order_mode(ru) == _anchor_order_mode(en)
    assert _anchor_order_mode(en).count("after_h3") == 68


def test_relative_links_and_embedded_images_resolve_and_match_manifest() -> None:
    manifest = json.loads(_read(MANIFEST_PATH))
    entries = manifest["images"]
    assert isinstance(entries, list) and entries
    by_file = {str(e["file"]): e for e in entries}

    for path, lang in ((RU_PATH, "ru"), (EN_PATH, "en")):
        text = _read(path)
        rel_links = re.findall(r"(?<!!)\]\(([^)#\s]+)(?:#[^)]+)?\)", text)
        for link in rel_links:
            if link.startswith(("http://", "https://", "mailto:")):
                continue
            assert (path.parent / link).resolve().is_file(), (path.name, link)

        imgs = re.findall(r"!\[[^\]]*\]\(([^)]+)\)", text)
        assert len(imgs) >= 10
        for rel in imgs:
            assert rel.startswith("screenshots/") and rel.endswith(".jpg"), rel
            img_path = (path.parent / rel).resolve()
            assert img_path.is_file() and img_path.stat().st_size > 10_000, rel
            assert rel.startswith(f"screenshots/{lang}/")
            manifest_rel_file = rel.removeprefix("screenshots/")
            entry = by_file.get(manifest_rel_file)
            assert entry is not None, rel
            assert entry["file"] == manifest_rel_file
            assert entry["lang"] == lang
            parts = rel.split("/")
            assert entry["theme"] == parts[2]
            assert float(entry["scale"]) == 1.0


def test_manifest_full_matrix_verification_and_budget() -> None:
    manifest = verify_manifest(
        MANIFEST_PATH,
        expected_build_sha=EXPECTED_BUILD_SHA,
        max_total_bytes=MAX_COMMITTED_BYTES,
    )
    assert manifest["source_binary_build_sha"] == EXPECTED_BUILD_SHA
    assert manifest["check_start_ok"] is True and manifest["client_library_free"] is True
    assert manifest["check_start_output"].startswith("CHECK-START OK")
    assert "/home/" not in str(manifest["source_binary"])
    assert re.fullmatch(r"[0-9a-f]{64}", str(manifest["source_binary_sha256"]))
    assert manifest["scale"] == 1.0

    entries = manifest["images"]
    assert set(CAPTURED_THEMES) <= set(THEME_IDS)
    assert len(entries) == 108
    by_pair = {(str(e["lang"]), str(e["theme"]), str(e["screen"])) for e in entries}
    expected_pairs = {
        (lang, theme, screen)
        for lang in ("ru", "en")
        for theme in CAPTURED_THEMES
        for screen in SCREEN_NAMES
    }
    assert by_pair == expected_pairs
    assert manifest["total_bytes"] == sum(int(e["bytes"]) for e in entries)

    all_files = [p for p in SHOTS_DIR.rglob("*") if p.is_file()]
    total_bytes = sum(p.stat().st_size for p in all_files)
    assert total_bytes <= MAX_COMMITTED_BYTES
    jpg_files = {p.relative_to(SHOTS_DIR).as_posix() for p in all_files if p.suffix == ".jpg"}
    manifest_rel = {str(e["file"]) for e in entries}
    assert jpg_files == manifest_rel

    ru, en = _read(RU_PATH), _read(EN_PATH)
    for theme in CAPTURED_THEMES:
        assert f"screenshots/ru/{theme}/" in ru, theme
        assert f"screenshots/en/{theme}/" in en, theme


def test_typography_no_private_tokens_and_ascii_python_sources() -> None:
    docs = (RU_PATH, EN_PATH, INDEX_PATH)
    for path in docs:
        text = _read(path)
        for bad in (DASH_EM, DASH_EN, YO_LOWER, YO_UPPER, "/home/", "." + "hub/"):
            assert bad not in text, (path.name, bad)
        assert not re.findall(r"\d,\d", text), path.name
        low = text.lower()
        for tok in PRIVATE_TOKENS:
            assert tok not in low, (path.name, tok)

    for py_path in (
        Path(__file__).resolve(),
        ROOT / "tests" / "unit" / "test_manual_screenshots.py",
        ROOT / "buildtools" / "manual_screenshots.py",
    ):
        src = _read(py_path)
        assert all(not (0x400 <= ord(ch) <= 0x4FF) for ch in src), py_path


def test_curated_exact_locale_labels_present_in_backticks() -> None:
    for lang, path in (("ru", RU_PATH), ("en", EN_PATH)):
        table = _flat_leaves(tomllib.loads(_read(LOCALES_DIR / f"{lang}.toml")))
        text = _read(path)
        missing: list[str] = []
        for key in CURATED_LABEL_KEYS:
            assert key in table, (lang, key)
            val = table[key].replace("&", "")
            assert "{" not in val
            if f"`{val}`" not in text:
                missing.append(key)
        assert missing == [], (lang, missing)
        assert f"`{table['common.not_implemented']}`" in text
        for shortcut in (
            "Ctrl+T",
            "Ctrl+W",
            "Ctrl+J",
            "Ctrl+B",
            "Ctrl+O",
            "Ctrl+S",
            "Ctrl+L",
            "Ctrl+,",
            "Ctrl+Shift+K",
            "Alt+1",
            "Alt+2",
            "Alt+3",
            "Alt+4",
            "F2",
            "F11",
            "Shift+F5",
            "F5",
            "F6",
            "F10",
        ):
            assert f"`{shortcut}`" in text, (lang, shortcut)


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_module_licence_instructions_use_the_dialog_labels(lang: str) -> None:
    text = _read(MANUAL_DIR / f"{lang}.md")
    section = text.split('<a id="sec-licences"></a>')[1].split('<a id="sec-troubleshooting"></a>')[
        0
    ]
    labels = _flat_leaves(tomllib.loads(_read(LOCALES_DIR / f"{lang}.toml")))
    for key in (
        "module",
        "all",
        "desktop",
        "search",
        "reset",
        "status",
        "field.modules",
        "own",
        "direct",
        "transitive",
        "optional",
        "conditional",
        "bundled",
        "full_text",
        "extra_text",
        "copy",
        "copied",
        "incomplete",
        "unavailable",
        "qt_note",
    ):
        # The Frames source search and the USB and PySide6 examples in section 9.8.
        value = labels[f"licences.{key}"].format(shown=1, total=3, extra="usb", name="GPL-3.0.txt")
        assert f"`{value}`" in section, (lang, key, value)


def test_referenced_locale_key_names_resolve() -> None:
    pattern = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*$")
    for lang, path in (("ru", RU_PATH), ("en", EN_PATH)):
        data = tomllib.loads(_read(LOCALES_DIR / f"{lang}.toml"))
        checked: set[str] = set()
        bad: list[str] = []
        for line in _prose_lines(_read(path)):
            for bt in re.findall(r"`([^`\n]+)`", line):
                if not bt.startswith(LOCALE_KEY_PREFIXES) or not pattern.match(bt):
                    continue
                if bt.endswith((".toml", ".py", ".json")):
                    continue
                checked.add(bt)
                if not _resolve_locale_node(data, bt.split(".")):
                    bad.append(bt)
        assert len(checked) >= 150, (lang, len(checked))
        assert bad == [], (lang, bad)


def test_appendix_json_examples_identical_and_executable() -> None:
    ru, en = _read(RU_PATH), _read(EN_PATH)
    proto_ru = _extract_json_after_anchor(ru, "sec-verified-example")
    proto_en = _extract_json_after_anchor(en, "sec-verified-example")
    assert proto_ru == proto_en

    exp_ru = _extract_json_after_anchor(ru, "sec-verified-experiment")
    exp_en = _extract_json_after_anchor(en, "sec-verified-experiment")
    assert exp_ru == exp_en

    pdoc = Codec(lazy.load).validate(proto_ru)
    assert pdoc.digest == EXPECTED_DIGEST
    assert not [i for i in pdoc.issues if i.level.value == "error"]

    proto_model = Projection().project(pdoc.root.tree())
    bf1 = resolve_and_build(proto_model, "read_temp", {"channel": 2})
    assert bf1.wire.hex(" ") == "aa 04 03 02 9a"
    bf2 = resolve_and_build(proto_model, "set_point", {"target": 300})
    assert bf2.wire.hex(" ") == "aa 05 04 01 2c 64 41"

    edoc = ExperimentCodec(lazy.load).validate(exp_ru)
    assert not [i for i in edoc.issues if i.level.value == "error"]
    exp_model = edoc.experiment
    bound = BoundProtocol(pdoc.protocol, timeout_ms=300)
    issues = preflight(exp_model, protocols={"meter": bound})
    assert issues == []

    res1 = DryRunDriver.run_document(exp_model, time_scale=1.0)
    assert res1.outcome is RunOutcome.COMPLETED
    assert res1.virtual_elapsed_ns == 610_000_000
    assert res1.wall_elapsed_ns == 610_000_000
    assert len(res1.journal) == 22
    assert res1.verdicts == {"meter": CleanupVerdict.DONE}

    res10 = DryRunDriver.run_document(exp_model, time_scale=10.0)
    assert res10.outcome is RunOutcome.COMPLETED
    assert res10.virtual_elapsed_ns == 610_000_000
    assert res10.wall_elapsed_ns == 61_000_000
    assert res10.journal == res1.journal


def test_default_shortcut_table_matches_actions_toml() -> None:
    actions = tomllib.loads(_read(ROOT / "src" / "protobench" / "resources" / "actions.toml"))
    assert isinstance(actions, dict) and len(actions) >= 40
    for path in (RU_PATH, EN_PATH):
        text = _read(path)
        section = text.split('<a id="sec-keys-defaults"></a>')[1]
        checked = 0
        for line in section.splitlines()[:60]:
            if not line.startswith("| `"):
                continue
            cells = line.split("|")
            if len(cells) < 5:
                continue
            listed = re.findall(r"`([^`]+)`", cells[3])
            first_id = cells[1].strip().strip("`")
            if first_id == "session_go_1":
                listed.extend(f"Ctrl+{i}" for i in range(1, 9))
            spec = actions.get(first_id)
            if not isinstance(spec, dict):
                continue
            keys = spec.get("keys", [])
            for key in keys:
                assert key in listed, (path.name, first_id, key)
            checked += 1
        assert checked >= 35, (path.name, checked)


def _flat_locale_strings(d: dict[str, object], pre: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in d.items():
        kk = f"{pre}.{k}" if pre else k
        if isinstance(v, dict):
            out.update(_flat_locale_strings(v, kk))
        elif isinstance(v, str):
            out[kk] = v
    return out


def test_fixed_literal_templates_and_button_names_exact() -> None:
    import tomllib

    loc = ROOT / "src" / "protobench" / "resources" / "locales"
    en_t = _flat_locale_strings(tomllib.loads((loc / "en.toml").read_text(encoding="utf-8")))
    ru_t = _flat_locale_strings(tomllib.loads((loc / "ru.toml").read_text(encoding="utf-8")))
    en_text = (ROOT / "docs" / "manual" / "en.md").read_text(encoding="utf-8")
    ru_text = (ROOT / "docs" / "manual" / "ru.md").read_text(encoding="utf-8")

    for key in (
        "exchange.save",
        "exchange.save_tip",
        "formats.migrated",
        "editor.json",
        "experiment.path_escape",
        "checksum.error.word_length",
        "settings.startup.reset",
        "settings.startup.unreadable",
    ):
        val = en_t[key]
        assert f"`{val}`" in en_text, (key, val)

    for key in (
        "escape.error.substitute",
        "editor.protocol",
        "editor.group_row",
        "settings.startup.unreadable",
    ):
        val = ru_t[key]
        assert f"`{val}`" in ru_text, (key, val)

    assert "`Save records` (`exchange.save`)" not in en_text
    assert "`USB generic` (`usb.hint.bulk`)" not in en_text
