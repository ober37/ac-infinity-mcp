"""Groups `currentMode` is class-specific — encode/decode matrices for #326 / #328.

The Groups endpoint numbers the same five modes differently on legacy controllers
(devType 11/18) and new-framework ones (devType 20/22). Two of the overlaps are
actively dangerous: `1`/`2` are on/off INVERTED, and `6` is VPD on legacy but CYCLE
on new-framework. Writing the legacy number to a new-framework controller is what
energized a grow light in #326.

Every assertion here is on the **exact** wire integer or the **exact** control
string. Substring assertions pass straight through the `_decode_modifiers` bug that
rendered an ON rule as a speed range, and a same-class round-trip is a tautology —
it passes with any self-consistent table, including the wrong one we shipped.
"""

import json
from pathlib import Path

import pytest

from ac_infinity_mcp.automation import _decode_modifiers, _decode_rule
from ac_infinity_mcp.client import build_add_groups_payload, build_groups_payload
from ac_infinity_mcp.controller import (
    ControllerType,
    detect_controller_type,
    groups_mode_code,
    groups_mode_name,
)

LEGACY = ControllerType.LEGACY
NEW = ControllerType.NEW_FRAMEWORK

MODES = ("on", "off", "cycle", "auto", "vpd")

# The two tables, spelled out literally. Deriving them from the source under test
# would assert nothing; these numbers came from Groups payloads captured off real
# hardware (legacy: C58ZA/8T4TC; new-framework: Q0KT4).
WIRE = {
    LEGACY: {"on": 1, "off": 2, "cycle": 3, "auto": 4, "vpd": 6},
    NEW: {"on": 2, "off": 1, "cycle": 6, "auto": 3, "vpd": 8},
}


def _payload(mode, ctype, **over):
    kwargs = dict(
        dev_id="X", ports=[1], clean_name="R", begin_time=540, end_time=1020,
        mode=mode, on_speed=5, controller_type=ctype,
    )
    kwargs.update(over)
    return build_groups_payload(**kwargs)


# ============ Encoder: exact wire integer, both classes ============


@pytest.mark.parametrize("ctype", [LEGACY, NEW])
@pytest.mark.parametrize("mode", MODES)
def test_encoder_writes_class_specific_wire_code(mode, ctype):
    assert _payload(mode, ctype)["currentMode"] == WIRE[ctype][mode]


@pytest.mark.parametrize("ctype", [LEGACY, NEW])
@pytest.mark.parametrize("mode", MODES)
def test_groups_mode_code_matches_wire_table(mode, ctype):
    assert groups_mode_code(ctype, mode) == WIRE[ctype][mode]


@pytest.mark.parametrize("ctype", [LEGACY, NEW])
@pytest.mark.parametrize("mode", MODES)
def test_add_groups_encoder_writes_class_specific_wire_code(mode, ctype):
    payload = build_add_groups_payload(
        dev_id="X", port=1, clean_name="R", on_speed=5, begin_time=540, end_time=1020,
        controller_type=ctype,
    )
    # build_add_groups_payload is the On-mode shim; it always writes the class's ON code.
    assert payload["currentMode"] == WIRE[ctype]["on"]


# ============ Decoder: exact control string, both classes ============


@pytest.mark.parametrize("ctype", [LEGACY, NEW])
@pytest.mark.parametrize("mode", MODES)
def test_decoder_reads_class_specific_wire_code(mode, ctype):
    assert _decode_rule({"currentMode": WIRE[ctype][mode]}, controller_type=ctype)["mode"] == mode


@pytest.mark.parametrize("ctype", [LEGACY, NEW])
@pytest.mark.parametrize("mode", MODES)
def test_table_inverse_property(mode, ctype):
    """NAMES[CODES[mode]] == mode, for every class and mode — the two directions
    are derived from one literal, so they cannot drift apart."""
    assert groups_mode_name(ctype, groups_mode_code(ctype, mode)) == mode


# ============ The two dangerous collisions, each its own named test ============


def test_on_off_are_inverted_between_classes():
    """This is the inversion that energized a grow light (#326).

    Legacy on=1/off=2; new-framework on=2/off=1. Writing the legacy `2` for "off"
    to a new-framework controller tells it ON.
    """
    assert _payload("off", LEGACY)["currentMode"] == 2
    assert _payload("off", NEW)["currentMode"] == 1
    assert _payload("on", LEGACY)["currentMode"] == 1
    assert _payload("on", NEW)["currentMode"] == 2

    assert _decode_rule({"currentMode": 2}, controller_type=LEGACY)["mode"] == "off"
    assert _decode_rule({"currentMode": 2}, controller_type=NEW)["mode"] == "on"
    assert _decode_rule({"currentMode": 1}, controller_type=LEGACY)["mode"] == "on"
    assert _decode_rule({"currentMode": 1}, controller_type=NEW)["mode"] == "off"


def test_wire_code_6_collides_vpd_and_cycle():
    """`6` is VPD on legacy and CYCLE on new-framework — the same integer, two modes."""
    assert groups_mode_name(LEGACY, 6) == "vpd"
    assert groups_mode_name(NEW, 6) == "cycle"
    assert _payload("vpd", LEGACY)["currentMode"] == 6
    assert _payload("cycle", NEW)["currentMode"] == 6


@pytest.mark.parametrize("mode", MODES)
def test_cross_class_round_trip_is_wrong_where_the_tables_differ(mode):
    """Decoding a new-framework payload with the legacy table must NOT reproduce the
    mode wherever the two tables disagree. A same-class round-trip passes even with
    one shared (wrong) table — this is the assertion that proves the gate is
    load-bearing.
    """
    encoded = _payload(mode, NEW)["currentMode"]
    # No skip: a skip here would go silent precisely when the two tables have collapsed
    # into one, which is the failure this test exists to catch.
    assert WIRE[LEGACY][mode] != encoded, f"{mode} must not share a code across classes"
    assert groups_mode_name(LEGACY, encoded) != mode


def test_off_encoded_for_new_framework_never_reads_as_on_anywhere():
    """The specific #326 safety property: an "off" rule written for a new-framework
    controller does not read as "on" under either table."""
    code = _payload("off", NEW)["currentMode"]
    assert groups_mode_name(NEW, code) == "off"
    # Legacy reads that same 1 as "on" — which is exactly why the class must be resolved
    # from the device and never assumed. Pinning the misread keeps the hazard visible.
    assert groups_mode_name(LEGACY, code) == "on"


# ============ _decode_modifiers keys on the resolved mode, not the raw int ============


def test_decode_modifiers_on_mode_renders_single_speed():
    """ON renders `speed N`, never a `0 (off)–N` range."""
    entry = {"onSpeed": 7, "offSpeed": 0}
    assert _decode_modifiers(entry, "on")[0] == "speed 7"


def test_decode_modifiers_non_on_mode_renders_range():
    entry = {"onSpeed": 7, "offSpeed": 0}
    assert _decode_modifiers(entry, "cycle")[0] == "speed 0 (off)–7"


def test_new_framework_on_rule_control_string_is_single_speed():
    """currentMode=2 on new-framework is ON — the control string must say `speed 7`,
    not the `speed 0 (off)–7` range the old integer-keyed check produced."""
    decoded = _decode_rule({"currentMode": 2, "onSpeed": 7, "offSpeed": 0}, controller_type=NEW)
    assert decoded["mode"] == "on"
    assert decoded["control"] == "runs at set speed; speed 7"


def test_legacy_code_2_on_new_framework_does_not_render_as_off():
    """The read-side of #328: the same entry decoded under both tables."""
    entry = {"currentMode": 2, "onSpeed": 7, "offSpeed": 0}
    assert _decode_rule(entry, controller_type=LEGACY)["mode"] == "off"
    assert _decode_rule(entry, controller_type=NEW)["mode"] == "on"


# ============ Unknown / malformed codes decode gracefully, per class ============

_UNRECOGNIZED = "a rule type I don't recognize yet — check this one in the AC Infinity app"


# The unknown sets differ by class, and getting this wrong is not academic: `4` is AUTO on
# legacy and four of the golden rules depend on it, while `8` is VPD only on new-framework.
_UNKNOWN = {
    LEGACY: [0, 5, 7, 8, 9, None, "3", -1, 99, 1.5, [], {}],
    NEW: [0, 4, 5, 7, 9, None, "3", -1, 99, 1.5, [], {}],
}


@pytest.mark.parametrize("ctype", [LEGACY, NEW])
def test_unknown_codes_decode_gracefully(ctype):
    """Nothing raises, and every unhandled code reads as grower-actionable text."""
    for code in _UNKNOWN[ctype]:
        decoded = _decode_rule({"currentMode": code}, controller_type=ctype)
        assert decoded["mode"] == "unknown", f"{code!r} decoded as {decoded['mode']}"
        assert decoded["control"] == _UNRECOGNIZED
        assert decoded["direction"] is None


def test_unknown_sets_are_class_qualified():
    """Pin the exact known sets. `4` is auto on legacy but unknown on new-framework; `8`
    is VPD on new-framework but unknown on legacy; `6` is known to both and means
    different things."""
    assert {c for c in range(-1, 12) if groups_mode_name(LEGACY, c)} == {1, 2, 3, 4, 6}
    assert {c for c in range(-1, 12) if groups_mode_name(NEW, c)} == {1, 2, 3, 6, 8}


@pytest.mark.parametrize("ctype", [LEGACY, NEW])
def test_every_known_code_decodes_to_a_known_mode(ctype):
    """Completeness pin: no table entry maps to a mode the decoder cannot render."""
    for mode in MODES:
        code = groups_mode_code(ctype, mode)
        assert _decode_rule({"currentMode": code}, controller_type=ctype)["mode"] == mode


@pytest.mark.parametrize("code", ["1", "3", 1.0, True, None, [], {}])
def test_only_real_ints_resolve(code):
    """Pre-#328 the decoder used `==` against int literals, so a string, float or bool has
    always read as unrecognised. `True == 1` in Python — a bool must not decode as ON.
    Coercing here would be a silent behaviour change on the field that decides whether a
    grower is told their equipment is running."""
    assert groups_mode_name(LEGACY, code) is None
    assert groups_mode_name(NEW, code) is None


# ============ The class argument is required — no silent legacy default ============


def test_build_groups_payload_requires_controller_type():
    with pytest.raises(TypeError):
        build_groups_payload(
            dev_id="X", ports=[1], clean_name="R", begin_time=0, end_time=1439,
            mode="off", on_speed=5,
        )


def test_build_add_groups_payload_requires_controller_type():
    with pytest.raises(TypeError):
        build_add_groups_payload(
            dev_id="X", port=1, clean_name="R", on_speed=5, begin_time=0, end_time=1439,
        )


def test_decode_rule_requires_controller_type():
    with pytest.raises(TypeError):
        _decode_rule({"currentMode": 1})


# ============ detect_controller_type feeds the right table ============


@pytest.mark.parametrize("dev_type,expected", [(11, LEGACY), (18, LEGACY), (20, NEW), (22, NEW)])
def test_devtype_selects_the_table(dev_type, expected):
    assert detect_controller_type({"devType": dev_type}) is expected
    assert groups_mode_code(detect_controller_type({"devType": dev_type}), "off") == \
        WIRE[expected]["off"]


# ============ Legacy golden file — the change must be a no-op on legacy ============

_GOLDEN = Path(__file__).resolve().parents[1] / "fixtures/captures/getgroups-legacy-2026-09-06.json"


def test_legacy_decode_is_byte_identical_to_pre_change_capture():
    """31 real entries off C58ZA (devType 11) and 8T4TC (devType 18), captured on `main`
    before the enum change. Legacy behaviour must not move by a single character.
    """
    golden = json.loads(_GOLDEN.read_text(encoding="utf-8"))
    checked = 0
    for code, dev in golden["devices"].items():
        ctype = detect_controller_type({"devType": dev["devType"]})
        assert ctype is LEGACY, f"{code} is not a legacy controller"
        for entry, expected in zip(dev["entries"], dev["decoded"], strict=True):
            assert _decode_rule(entry, controller_type=LEGACY) == expected
            checked += 1
    assert checked == 31, f"golden capture changed size: {checked}"


def test_golden_capture_covers_every_legacy_mode():
    """A regression baseline that only exercised one mode would pass vacuously."""
    golden = json.loads(_GOLDEN.read_text(encoding="utf-8"))
    seen = {d["mode"] for dev in golden["devices"].values() for d in dev["decoded"]}
    assert set(MODES) <= seen, f"golden capture is missing modes: {set(MODES) - seen}"


# ============ Tool boundary — a devType-20 device end-to-end ============
#
# Every one of the assertions above calls the encoder/decoder directly. That is exactly
# how the original bug survived: a threading site that forgets to pass the device's class
# still passes a direct-call suite. These drive the MCP tools with a devType-20 fixture,
# so a missed site shows up as a wrong mode in the tool's own JSON.

import copy  # noqa: E402

from ac_infinity_mcp.server import (  # noqa: E402
    add_automation_rule,
    create_advance_automation,
    get_advance_automation,
    list_advance_automations,
    update_automation_rule,
)
from tests.fixtures.ai_plus_device_fixtures import AI_PLUS_DEVICE  # noqa: E402

AI_PLUS_CODE = AI_PLUS_DEVICE["devCode"]


def _ai_plus_entry(**over):
    """One new-framework Groups entry. currentMode defaults to 2 = ON on this class."""
    entry = {
        "advId": 9001, "advName": "Lights", "isOn": 1, "runState": 1,
        "currentMode": 2, "onSpeed": 7, "offSpeed": 0, "grouptDevType": 1,
        "advKey": "1-0", "beginTime": 255, "endTime": 255, "onTimeSwitch": 0,
        "groupNums": 1, "sortType": 6, "subNumber": 0, "subNumberSort": 0,
        # switchTime bit 7 set = the 24/7 toggle, consistent with the 255 begin/end
        # sentinels above (Quirk 21).
        "switchTime": 255, "sensorModeDataNum": 0,
    }
    entry.update(over)
    return entry


@pytest.fixture
def ai_plus_client(mock_client):
    """mock_client re-pointed at the devType-20 fixture."""
    device = copy.deepcopy(AI_PLUS_DEVICE)
    # The shared fixture carries no zoneId, which renders the "timezone unknown" variant.
    # Give it a real zone so the schedule assertions exercise the qualifier a grower sees.
    device["zoneId"] = "America/Chicago"
    mock_client.get_devices.return_value = [device]
    mock_client.get_advance_automations.return_value = [_ai_plus_entry()]
    return mock_client


async def test_get_advance_automation_decodes_new_framework_on(ai_plus_client):
    """currentMode=2 on devType 20 is ON. Under the legacy table this tool reported
    the grower's running light as "off" (#328)."""
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    rule = data["rules"][0]
    assert rule["_mode"] == "on"
    assert rule["control"].startswith("runs at set speed; speed 7")


async def test_get_advance_automation_decodes_new_framework_cycle_not_vpd(ai_plus_client):
    """`6` is CYCLE here, VPD on legacy — the collision, seen through the tool."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=6, cycleOn=600, cycleOff=1200)
    ]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    rule = data["rules"][0]
    assert rule["_mode"] == "cycle"
    assert "cycle 10 min on / 20 min off" in rule["control"]
    assert "VPD" not in rule["control"]


async def test_list_advance_automations_does_not_crash_on_new_framework(ai_plus_client):
    """A no-crash smoke test only. `list_advance_automations` emits automation_id / name /
    enabled / currently_running and nothing mode-derived, so it cannot assert the class fix
    — that gap is #339. Keeping the weaker claim honest rather than implying coverage."""
    data = json.loads(await list_advance_automations(AI_PLUS_CODE))
    assert [a["name"] for a in data["automations"]] == ["Lights"]


async def test_get_advance_automation_decodes_new_framework_off(ai_plus_client):
    """currentMode=1 is OFF on this class. Legacy reads the same 1 as ON — the read-side
    mirror of the #326 hazard."""
    ai_plus_client.get_advance_automations.return_value = [_ai_plus_entry(currentMode=1)]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["rules"][0]["_mode"] == "off"


async def test_create_advance_automation_dry_run_previews_new_framework_off_code(ai_plus_client):
    """The #326 write itself: an "off" automation created on a devType-20 controller must
    put 1 on the wire, not the legacy 2 (which that controller reads as ON)."""
    data = json.loads(await create_advance_automation(
        AI_PLUS_CODE, "Lights Off", on_speed=1, port=1, mode="off", dry_run=True,
    ))
    assert data["payload"]["currentMode"] == 1


async def test_create_advance_automation_live_writes_new_framework_off_code(ai_plus_client):
    data = json.loads(await create_advance_automation(
        AI_PLUS_CODE, "Lights Off", on_speed=1, port=1, mode="off", dry_run=False,
    ))
    assert "error" not in data, data
    sent = ai_plus_client.create_advance_automation.call_args.args[1]
    assert sent["currentMode"] == 1


async def test_create_advance_automation_legacy_off_code_is_unchanged(mock_client):
    """The same call on a legacy controller still writes 2 — this fix must not move
    legacy behaviour."""
    data = json.loads(await create_advance_automation(
        "C58ZA", "Lights Off", on_speed=1, port=1, mode="off", dry_run=True,
    ))
    assert data["payload"]["currentMode"] == 2


# ---- Edit path: the same-mode overlay is chosen from the decoded mode ----


async def test_same_mode_edit_on_new_framework_takes_the_auto_overlay(ai_plus_client):
    """currentMode=3 is AUTO on devType 20 (CYCLE on legacy). The edit must take the auto
    overlay and emit no cycle keys — under the legacy table this wrote cycleOn/cycleOff
    onto an auto rule."""
    ai_plus_client.get_advance_automations.return_value = [
        # switchTime 127 (not the base 255) so this entry is genuinely scheduled: the
        # edit path is about the auto overlay, and a continuous flag would make the window
        # inert. (255 alongside real begin/end times is NOT impossible — 7 of the 31
        # entries in the golden capture are exactly that; the renderer just treats bit 7
        # as authoritative.)
        _ai_plus_entry(
            currentMode=3, beginTime=540, endTime=180, switchTime=127, advName="Lights"
        )
    ]
    await update_automation_rule(
        AI_PLUS_CODE, "Lights", [1], begin_time=540, end_time=180,
        temp_high_f=85, dry_run=False,
    )
    sent = ai_plus_client.update_advance_automation.call_args.args[1]
    assert sent["autoHighTempF"] == 85
    assert sent["autoHighTempSwitch"] == 1
    assert sent["currentMode"] == 3
    # The contract is "emits no cycle keys", not "emits zeroed ones" — `== 0` would still
    # pass if a future overlay started writing cycleOn: 0 onto an auto rule.
    assert "cycleOn" not in sent
    assert "cycleOff" not in sent


# ============ sensorModeData degradation — "no rule set" must not lie ============
#
# Some new-framework app-created rules keep their real configuration in `sensorModeData`,
# which this project does not decode. The legacy trigger fields then sit at their rails and
# the decoder used to report "auto (no rule set)" for a rule actively running a heater.
# A grower told that may recreate the automation on live equipment, or set a threshold that
# overlays the legacy fields while the real rule sits in `sensorModeData` — two disagreeing
# sources of truth on a heater.

_RULE_SET_ELSEWHERE = "rule set in the AC Infinity app — I can't read its details yet"


def _inactive_auto(**over):
    """An auto rule with every legacy trigger switch off — nothing decodable."""
    entry = {
        "currentMode": None, "onSpeed": 10, "offSpeed": 0,
        "autoHighTempSwitch": 0, "autoLowTempSwitch": 0,
        "autoHighHumiSwitch": 0, "autoLowHumiSwitch": 0,
        "targetTempSwitch": 0, "targetHumiSwitch": 0,
    }
    entry.update(over)
    return entry


def test_legacy_inactive_auto_still_says_no_rule_set():
    """Legacy has no sensorModeData path — the reassuring wording is correct there and
    must not move."""
    entry = _inactive_auto(currentMode=groups_mode_code(LEGACY, "auto"))
    assert "auto (no rule set)" in _decode_rule(entry, controller_type=LEGACY)["control"]


def test_new_framework_inactive_auto_with_explicit_zero_says_no_rule_set():
    """An explicit count of 0 means the rule genuinely keeps its config in the named
    fields — the reassurance is earned."""
    entry = _inactive_auto(currentMode=groups_mode_code(NEW, "auto"), sensorModeDataNum=0)
    assert "auto (no rule set)" in _decode_rule(entry, controller_type=NEW)["control"]


@pytest.mark.parametrize("count", [1, 2, 3])
def test_new_framework_inactive_auto_with_a_count_admits_the_gap(count):
    entry = _inactive_auto(currentMode=groups_mode_code(NEW, "auto"), sensorModeDataNum=count)
    control = _decode_rule(entry, controller_type=NEW)["control"]
    assert f"auto ({_RULE_SET_ELSEWHERE})" in control
    assert "no rule set" not in control


def test_absent_count_takes_the_cautious_branch():
    """`sensorModeDataNum` is undocumented and appears in no committed capture. Defaulting
    a missing key to 0 would produce exactly the false reassurance this guards against."""
    entry = _inactive_auto(currentMode=groups_mode_code(NEW, "auto"))
    assert "sensorModeDataNum" not in entry
    control = _decode_rule(entry, controller_type=NEW)["control"]
    assert f"auto ({_RULE_SET_ELSEWHERE})" in control


@pytest.mark.parametrize("raw", [None, "", "abc", [], {}, "0", "00", 0.0, False])
def test_unparseable_count_takes_the_cautious_branch(raw):
    """`"0"`, `"00"`, `0.0` and `False` are the values the strictness rewrite actually
    changed — the old `int()` coercion routed all four to the reassuring "no rule set".
    Only a real int 0 earns that now, matching groups_mode_name's policy."""
    entry = _inactive_auto(currentMode=groups_mode_code(NEW, "auto"), sensorModeDataNum=raw)
    assert _RULE_SET_ELSEWHERE in _decode_rule(entry, controller_type=NEW)["control"]


def test_vpd_gets_the_same_treatment_as_auto():
    """The VPD twin — rev 3 of the plan specified auto only, and the two clauses sit two
    lines apart."""
    base = {"currentMode": groups_mode_code(NEW, "vpd"), "onSpeed": 10, "offSpeed": 0,
            "highVpdSwitch": 0, "lowVpdSwitch": 0, "targetVpdSwitch": 0}
    assert f"VPD ({_RULE_SET_ELSEWHERE})" in _decode_rule(
        {**base, "sensorModeDataNum": 2}, controller_type=NEW)["control"]
    assert "VPD (no rule set)" in _decode_rule(
        {**base, "sensorModeDataNum": 0}, controller_type=NEW)["control"]


def test_the_clause_composes_as_a_phrase_not_a_sentence():
    """automation.py joins clauses with "; " and the result also lands in the one-line
    disambiguation list, so this has to stay a noun phrase."""
    entry = _inactive_auto(currentMode=groups_mode_code(NEW, "auto"), sensorModeDataNum=1)
    control = _decode_rule(entry, controller_type=NEW)["control"]
    assert control == f"auto ({_RULE_SET_ELSEWHERE}); speed 0 (off)–10"


# ============ human_summary reflects the rule, not just a speed ============


async def test_human_summary_substitutes_the_control_for_a_cycle_rule(ai_plus_client):
    """#328: a cycle rule was summarised as "runs continuously at speed 7", which states
    the opposite of what the equipment does."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=6, cycleOn=600, cycleOff=1200)
    ]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["human_summary"] == (
        "'Lights' — cycle 10 min on / 20 min off; speed 0 (off)–7; runs continuously."
        " Currently enabled."
    )


async def test_human_summary_for_an_on_rule_is_unchanged(ai_plus_client):
    """On rules keep the existing wording byte-for-byte."""
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["human_summary"] == "'Lights' runs continuously at speed 7, currently enabled."


async def test_human_summary_for_an_unknown_rule_admits_it(ai_plus_client):
    """An unrecognised code must NOT fall back to "runs continuously at speed 7" — that
    would assert a confident behaviour in the same response whose rule list says the rule
    can't be read. Two opposite claims, and this is the one Claude reads aloud."""
    ai_plus_client.get_advance_automations.return_value = [_ai_plus_entry(currentMode=99)]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["human_summary"] == (
        "'Lights' uses a rule type I don't recognize yet — check this one in the"
        " AC Infinity app. It runs around the clock. Currently enabled."
    )
    assert "speed 7" not in data["human_summary"]


async def test_legacy_human_summary_for_an_auto_rule_names_the_trigger(mock_client):
    """The same improvement on legacy — driven through the tool so the threading is real."""
    mock_client.get_advance_automations.return_value = [{
        "advId": 7001, "advName": "Heat", "isOn": 1, "runState": 1,
        "currentMode": groups_mode_code(LEGACY, "auto"), "onSpeed": 10, "offSpeed": 0,
        "grouptDevType": 1, "advKey": "1-0", "beginTime": 255, "endTime": 255,
        "onTimeSwitch": 1, "switchTime": 127,
        "autoLowTempSwitch": 1, "autoLowTempF": 70,
    }]
    data = json.loads(await get_advance_automation("C58ZA", "7001"))
    assert "temperature: on below 70°F" in data["human_summary"]
    assert data["human_summary"].endswith("Currently enabled.")


# ============ The two write sites the direct-call matrix does not watch ============
#
# QA mutation experiment: forcing every threading site to LEGACY fails only the tool-boundary
# tests. add_automation_rule and update_automation_rule's mode-change path both put
# currentMode on the wire for a new-framework device, and neither had a boundary test — under
# that mutation both wrote 2 for mode="off", the value that energized the grow light in #326.


async def test_add_automation_rule_writes_new_framework_off_code(ai_plus_client):
    """Appending an Off rule to an existing program is a separate encoder call site from
    create_advance_automation, and the direct-call matrix does not reach it."""
    ai_plus_client.get_advance_automations.return_value = [_ai_plus_entry(advName="Night")]
    result = json.loads(await add_automation_rule(
        AI_PLUS_CODE, "Night", [1], begin_time=1260, end_time=360,
        mode="off", dry_run=False,
    ))
    assert "error" not in result, result
    sent = ai_plus_client.create_advance_automation.call_args.args[1]
    assert sent["currentMode"] == 1, "legacy 2 here reads as ON on a devType-20 controller"


async def test_update_automation_rule_mode_change_writes_new_framework_off_code(
    ai_plus_client,
):
    """The explicit mode-change path rebuilds the full per-mode signature, so it is a second
    independent encoder call site."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=2, beginTime=1260, endTime=360, switchTime=127,
                       advName="Night")
    ]
    result = json.loads(await update_automation_rule(
        AI_PLUS_CODE, "Night", [1], begin_time=1260, end_time=360,
        mode="off", dry_run=False,
    ))
    assert "error" not in result, result
    sent = ai_plus_client.update_advance_automation.call_args.args[1]
    assert sent["currentMode"] == 1, "legacy 2 here reads as ON on a devType-20 controller"


async def test_legacy_write_sites_still_emit_the_legacy_off_code(mock_client):
    """The mirror of the two above: legacy must not move."""
    mock_client.get_advance_automations.return_value = [{
        "advId": 6001, "advName": "Night", "isOn": 1, "runState": 1, "currentMode": 1,
        "onSpeed": 5, "offSpeed": 0, "grouptDevType": 1, "advKey": "1-0",
        "beginTime": 1260, "endTime": 360, "onTimeSwitch": 0, "switchTime": 127,
        "groupNums": 1, "sortType": 6, "subNumber": 0, "subNumberSort": 0,
    }]
    await add_automation_rule(
        "C58ZA", "Night", [1], begin_time=1260, end_time=360, mode="off", dry_run=False,
    )
    assert mock_client.create_advance_automation.call_args.args[1]["currentMode"] == 2


# ---- The preview must be the payload that gets sent ----


async def test_preview_payload_matches_the_sent_payload(ai_plus_client):
    """The preview is built with port_type=0 to stay read-free (#300), and the code comment
    promises that is the only difference. Nothing asserted it, so the preview could drift
    from reality — which would re-hide the class of bug the preview exists to expose.
    With no existing rule on the port, resolve_port_type also yields 0, so they match
    exactly; the divergent case is the test below."""
    args = (AI_PLUS_CODE, "Lights Off")
    kwargs = dict(on_speed=1, port=1, mode="off")
    preview = json.loads(await create_advance_automation(*args, **kwargs, dry_run=True))
    await create_advance_automation(*args, **kwargs, dry_run=False)
    sent = ai_plus_client.create_advance_automation.call_args.args[1]

    assert _differing(preview["payload"], sent) == set()
    assert preview["payload"]["currentMode"] == sent["currentMode"] == 1


_MISSING = object()


def _differing(a: dict, b: dict) -> set:
    """Keys that differ, counting an absent key as different from a present None."""
    return {k for k in set(a) | set(b) if a.get(k, _MISSING) != b.get(k, _MISSING)}


async def test_preview_diverges_from_the_sent_payload_in_port_type_alone(ai_plus_client):
    """With an existing outlet rule on the port, the live path resolves portType=1 while the
    preview keeps 0. That one field is the whole permitted difference — anything else means
    the preview stopped predicting the write, and `currentMode` must be identical."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(grouptDevType=1, portType=1)
    ]
    args, kwargs = (AI_PLUS_CODE, "Lights Off"), dict(on_speed=1, port=1, mode="off")
    preview = json.loads(await create_advance_automation(*args, **kwargs, dry_run=True))
    await create_advance_automation(*args, **kwargs, dry_run=False)
    sent = ai_plus_client.create_advance_automation.call_args.args[1]

    assert preview["payload"]["portType"] == 0
    assert sent["portType"] == 1
    assert _differing(preview["payload"], sent) == {"portType"}
    assert preview["payload"]["currentMode"] == sent["currentMode"] == 1


# ---- Off-rule summary must not contradict itself ----


async def test_off_rule_human_summary_does_not_say_off_and_enabled(ai_plus_client):
    """`_decode_rule` renders an Off rule's control as the bare word "off", which composed
    into "'Lights' off, currently enabled." — two words that contradict each other in one
    sentence, on the exact rule type that started #326. A grower reading it as "this
    automation isn't doing anything" switches the port on manually and fights it."""
    ai_plus_client.get_advance_automations.return_value = [_ai_plus_entry(currentMode=1)]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["human_summary"] == (
        "'Lights' holds Fan Port (Port 1) off around the clock. Currently enabled."
    )


async def test_legacy_off_rule_human_summary_matches(mock_client):
    mock_client.get_advance_automations.return_value = [{
        "advId": 6002, "advName": "Kill Switch", "isOn": 1, "runState": 1, "currentMode": 2,
        "onSpeed": 0, "offSpeed": 0, "grouptDevType": 1, "advKey": "1-0",
        "beginTime": 255, "endTime": 255, "onTimeSwitch": 1, "switchTime": 255,
    }]
    data = json.loads(await get_advance_automation("C58ZA", "6002"))
    assert data["human_summary"] == (
        "'Kill Switch' holds Intake Fan (Port 1) off around the clock. Currently enabled."
    )


# ---- Port label must not double ----


async def test_create_preview_does_not_double_an_unnamed_port_label(ai_plus_client):
    """`port_name` already falls back to "Port N", so f"{port_name} (Port {port})" produced
    "Port 3 (Port 3)". The codebase has fought this before — test_server.py asserts against
    the same doubling on human_summary."""
    device = copy.deepcopy(AI_PLUS_DEVICE)
    device["deviceInfo"]["ports"] = [{"port": 3, "portName": "", "speak": 0, "portsLoad": 0}]
    ai_plus_client.get_devices.return_value = [device]
    data = json.loads(await create_advance_automation(
        AI_PLUS_CODE, "Lights Off", on_speed=1, port=3, mode="off", dry_run=True,
    ))
    assert data["rule"]["ports"] == "Port 3"


async def test_create_preview_keeps_name_and_number_for_a_named_port(ai_plus_client):
    data = json.loads(await create_advance_automation(
        AI_PLUS_CODE, "Lights Off", on_speed=1, port=1, mode="off", dry_run=True,
    ))
    assert data["rule"]["ports"] == "Fan Port (Port 1)"


# ============ human_summary keeps the schedule, and reconciles its two sources ============
#
# Round 2 found the round-1 fix had thrown the window away on the Off branch and had started
# repeating a stale one on the others. `human_summary` reads from two independent schedule
# fields — onTimeSwitch (the app's Continuous toggle) and switchTime bit 7 — and real data
# disagrees between them in BOTH directions, so each is a false positive for the other's
# shape. These pin the reconciliation.

_TZ = " (America/Chicago)"


def _scheduled_off(**over):
    """A real captured shape: Off, scheduled 22:00–06:00 every day, toggle off."""
    base = dict(
        currentMode=1, beginTime=1320, endTime=360, switchTime=127, onTimeSwitch=0
    )
    return _ai_plus_entry(**{**base, **over})


async def test_scheduled_off_rule_keeps_its_window(ai_plus_client):
    """An Off rule with a window leaves the port FREE outside it. Dropping the window told
    a grower their heater was held off when it runs sixteen hours a day — and the same
    response's rules[].window carried the hours, so it contradicted itself."""
    ai_plus_client.get_advance_automations.return_value = [_scheduled_off()]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["human_summary"] == (
        f"'Lights' holds Fan Port (Port 1) off every day 22:00–06:00{_TZ}."
        " Currently enabled."
    )
    # The summary must agree with the rule list beside it.
    assert data["rules"][0]["window"] == f"22:00–06:00{_TZ}"


async def test_scheduled_unknown_rule_keeps_its_window(ai_plus_client):
    """The schedule is knowable even when the mode is not."""
    ai_plus_client.get_advance_automations.return_value = [_scheduled_off(currentMode=99)]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["human_summary"] == (
        "'Lights' uses a rule type I don't recognize yet — check this one in the"
        f" AC Infinity app. It runs every day 22:00–06:00{_TZ}. Currently enabled."
    )


async def test_continuous_toggle_overrides_a_stale_clock_window(ai_plus_client):
    """onTimeSwitch=1 with a day bitmask: the entry still carries 09:00–17:00 but the
    Continuous toggle overrides it. Repeating that window told a grower their 24/7 cycle
    stopped at 17:00 — they add a second rule and double up equipment already running.
    This shape is real: 'Clone Transplant' in the golden capture is (127, 1)."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=6, cycleOn=900, cycleOff=2700,
                       beginTime=540, endTime=1020, switchTime=127, onTimeSwitch=1)
    ]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["human_summary"] == (
        "'Lights' — cycle 15 min on / 45 min off; speed 0 (off)–7; runs continuously."
        " Currently enabled."
    )
    assert "09:00" not in data["human_summary"]
    # …and it must agree with the schedule block in the same response.
    assert data["schedule"]["mode"] == "continuous"


async def test_no_timezone_is_glued_to_a_continuous_rule(ai_plus_client):
    """The mirror case: switchTime bit 7 set with real begin/end times, which is what every
    continuous rule this server writes looks like (7 of 31 golden entries). is_scheduled is
    a false positive there, so the timezone must not be appended to "runs continuously"."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=6, cycleOn=900, cycleOff=2700,
                       beginTime=540, endTime=1020, switchTime=255, onTimeSwitch=0)
    ]
    summary = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))["human_summary"]
    assert summary.endswith("runs continuously. Currently enabled.")
    assert "America/Chicago" not in summary


async def test_scheduled_cycle_rule_keeps_its_timezone(ai_plus_client):
    """And the genuinely-scheduled case still gets the qualifier — clock times with no zone
    are the trap this tool's docstring devotes a paragraph to."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=6, cycleOn=900, cycleOff=2700,
                       beginTime=540, endTime=1020, switchTime=127, onTimeSwitch=0)
    ]
    summary = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))["human_summary"]
    assert summary == (
        "'Lights' — cycle 15 min on / 45 min off; speed 0 (off)–7;"
        f" every day 09:00–17:00{_TZ}. Currently enabled."
    )


async def test_scheduled_on_rule_states_its_days(ai_plus_client):
    """On rules were the last branch still omitting the day mask. Keeping this sentence
    byte-identical to pre-#328 was deliberate while the siblings churned, but once Off and
    unknown started saying "Mon–Fri" it left the summary contradicting the `control` string
    in the same response — the defect class this PR exists to remove."""
    ai_plus_client.get_advance_automations.return_value = [_scheduled_off(currentMode=2)]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["human_summary"] == (
        f"'Lights' runs at speed 7 every day 22:00–06:00{_TZ}, currently enabled."
    )
    # The summary and the rule list must state the same schedule.
    assert "every day 22:00–06:00" in data["rules"][0]["control"]


async def test_scheduled_on_rule_keeps_its_day_mask(ai_plus_client):
    """A Mon–Fri lights schedule read back as "from 09:00 to 17:00" — a grower believes the
    lights run weekends."""
    ai_plus_client.get_advance_automations.return_value = [
        _scheduled_off(currentMode=2, switchTime=31)
    ]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["human_summary"] == (
        f"'Lights' runs at speed 7 Mon–Fri 22:00–06:00{_TZ}, currently enabled."
    )
    assert "Mon–Fri" in data["rules"][0]["control"]


async def test_off_rule_with_unreadable_ports_does_not_claim_ports(ai_plus_client):
    """grouptDevType=0 → governed_ports is empty. The plural fallback used to assert ports
    the tool had just failed to identify."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=1, grouptDevType=0)
    ]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["governed_ports"] == []
    # The ports are unknown; the schedule is not, and the response already carries it.
    assert data["human_summary"] == (
        "'Lights' holds its ports off around the clock, but I couldn't read which ports"
        " it covers — check it in the AC Infinity app. Currently enabled."
    )


# ============ The audit trail is a plan-§5 control, so it gets a test ============


async def test_groups_write_logs_the_class_and_the_wire_code(ai_plus_client, caplog):
    """#326 was diagnosed on live hardware by a human looking at a light fixture, because
    nothing recorded the currentMode actually sent. A no-op here failed zero tests."""
    import logging
    with caplog.at_level(logging.INFO, logger="ac_infinity_mcp.server"):
        await create_advance_automation(
            AI_PLUS_CODE, "Lights Off", on_speed=1, port=1, mode="off", dry_run=False,
        )
    line = next(r.getMessage() for r in caplog.records if "currentMode=" in r.getMessage())
    assert "class=new_framework" in line
    assert "mode=off" in line
    assert "currentMode=1" in line
    assert AI_PLUS_CODE in line


async def test_dry_run_does_not_log_a_write(ai_plus_client, caplog):
    import logging
    with caplog.at_level(logging.INFO, logger="ac_infinity_mcp.server"):
        await create_advance_automation(
            AI_PLUS_CODE, "Lights Off", on_speed=1, port=1, mode="off", dry_run=True,
        )
    assert not [r for r in caplog.records if "currentMode=" in r.getMessage()]


async def test_legacy_write_logs_the_legacy_class_and_code(mock_client, caplog):
    import logging
    with caplog.at_level(logging.INFO, logger="ac_infinity_mcp.server"):
        await create_advance_automation(
            "C58ZA", "Lights Off", on_speed=1, port=1, mode="off", dry_run=False,
        )
    line = next(r.getMessage() for r in caplog.records if "currentMode=" in r.getMessage())
    assert "class=legacy" in line
    assert "currentMode=2" in line


def test_the_audit_line_never_carries_the_payload(caplog):
    """Three scalars, never the dict — it holds advName and every rule field."""
    import logging

    from ac_infinity_mcp.server import _log_groups_write
    with caplog.at_level(logging.INFO, logger="ac_infinity_mcp.server"):
        _log_groups_write(
            "t", "C58ZA", {"devType": 11},
            "off", {"currentMode": 2, "advName": "x", "canary": "SHOULD-NOT-APPEAR"},
        )
    assert "SHOULD-NOT-APPEAR" not in caplog.text
    assert "advName" not in caplog.text


# ============ The unresolved-class fallback is the only guard against a silent guess ============


def test_unresolved_controller_class_warns_and_names_the_caller(caplog):
    """Flipping this branch's return value failed zero tests. It is the last thing standing
    between a missing device and a silent LEGACY guess on grower-facing conflict text."""
    import logging

    from ac_infinity_mcp.server import _ctype
    with caplog.at_level(logging.WARNING, logger="ac_infinity_mcp.server"):
        assert _ctype(None, "set_port_speed") is LEGACY
    assert "set_port_speed" in caplog.text
    assert "assuming legacy" in caplog.text


def test_resolved_controller_class_does_not_warn(caplog):
    import logging

    from ac_infinity_mcp.server import _ctype
    with caplog.at_level(logging.WARNING, logger="ac_infinity_mcp.server"):
        assert _ctype({"devType": 20}) is NEW
    assert caplog.text == ""


# ============ One schedule truth: the response must not contradict itself (#329) ============
#
# Three fields answer "when does this run?" — `schedule`, each rule's `window`, and
# `human_summary`. They read from two sources that disagree in real data, and round 2 fixed
# only one of them, so one response called the same automation both continuous and
# scheduled. These pin all three against each other in BOTH contradiction shapes.


def _assert_all_three_agree_continuous(data, summary):
    """All three fields say 24/7, and the summary is pinned exactly.

    A substring check here would be exploitable: replacing the whole sentence with
    "'Lights' around the clock." — no verb, no speed — passed an `or` of two substrings.
    """
    assert data["schedule"]["mode"] == "continuous"
    assert data["schedule"]["begin_time"] is None
    assert data["schedule"]["end_time"] is None
    assert data["rules"][0]["window"] == "runs continuously"
    # `control` too: without it the fail-safe branch runs and its output goes unchecked,
    # and the rule object can say "every day 09:00–17:00" beside "runs continuously".
    assert data["rules"][0]["control"].endswith("runs continuously")
    assert "09:00" not in data["rules"][0]["control"]
    assert data["human_summary"] == summary
    assert "09:00" not in data["human_summary"]


async def test_bit7_with_real_times_is_continuous_everywhere(ai_plus_client):
    """switchTime bit 7 set, onTimeSwitch=0, real begin/end — 7 of the 31 entries in the
    golden capture, and the shape every continuous rule this server writes. `schedule` used
    to call it scheduled while rules[].window called it continuous (#329)."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=2, beginTime=540, endTime=1020,
                       switchTime=255, onTimeSwitch=0)
    ]
    _assert_all_three_agree_continuous(
        json.loads(await get_advance_automation(AI_PLUS_CODE, "9001")),
        "'Lights' runs continuously at speed 7, currently enabled.",
    )


async def test_continuous_toggle_with_a_day_mask_is_continuous_everywhere(ai_plus_client):
    """The inverse shape: onTimeSwitch=1 with bit 7 clear. 'Clone Transplant' in the
    capture."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=2, beginTime=540, endTime=1020,
                       switchTime=127, onTimeSwitch=1)
    ]
    _assert_all_three_agree_continuous(
        json.loads(await get_advance_automation(AI_PLUS_CODE, "9001")),
        "'Lights' runs continuously at speed 7, currently enabled.",
    )


async def test_off_rule_with_bit7_and_real_times_says_around_the_clock(ai_plus_client):
    """Deleting the 24/7 guard from the window phrase passed all 1703 tests, because every
    Off test used a shape where it did not matter. 'Automation 1' in the golden capture is
    exactly this: an Off rule, switchTime=255, beginTime=540, endTime=1020. Reporting it as
    off 09:00–17:00 implies the port is free the other sixteen hours."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=1, beginTime=540, endTime=1020,
                       switchTime=255, onTimeSwitch=0)
    ]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["human_summary"] == (
        "'Lights' holds Fan Port (Port 1) off around the clock. Currently enabled."
    )
    assert "09:00" not in data["human_summary"]


async def test_unknown_rule_with_bit7_and_real_times_says_around_the_clock(ai_plus_client):
    """The same guard, on the other branch that reads it."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=99, beginTime=540, endTime=1020,
                       switchTime=255, onTimeSwitch=0)
    ]
    summary = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))["human_summary"]
    assert summary.endswith("It runs around the clock. Currently enabled.")
    assert "09:00" not in summary


async def test_on_rule_with_bit7_and_real_times_is_not_given_a_window(ai_plus_client):
    """The On branch reads `is_scheduled`, so the reconciliation has to live there rather
    than in each branch. Before this, a continuous On automation created by this very
    server read back as "runs at speed 7 from 09:00 to 17:00"."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=2, beginTime=540, endTime=1020,
                       switchTime=255, onTimeSwitch=0)
    ]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["human_summary"] == "'Lights' runs continuously at speed 7, currently enabled."
    assert data["rules"][0]["window"] == "runs continuously"


# ---- The day mask must survive into the wordless branches ----


async def test_off_rule_keeps_its_day_mask(ai_plus_client):
    """Write an Off rule for weekdays and read it back. Building the phrase from the raw
    clock pair dropped "Mon–Fri" from the entire response, telling a grower their heater is
    held off every night when it runs Saturday and Sunday."""
    ai_plus_client.get_advance_automations.return_value = [
        _scheduled_off(switchTime=31)  # Mon–Fri
    ]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["human_summary"] == (
        f"'Lights' holds Fan Port (Port 1) off Mon–Fri 22:00–06:00{_TZ}. Currently enabled."
    )


async def test_unknown_rule_keeps_its_day_mask(ai_plus_client):
    ai_plus_client.get_advance_automations.return_value = [
        _scheduled_off(currentMode=99, switchTime=31)
    ]
    summary = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))["human_summary"]
    assert f"It runs Mon–Fri 22:00–06:00{_TZ}." in summary


async def test_degenerate_window_reads_as_around_the_clock(ai_plus_client):
    """begin == end. `_rule_window_str` already calls this "always active"; the summary said
    "from 12:00 to 12:00"."""
    ai_plus_client.get_advance_automations.return_value = [
        _scheduled_off(beginTime=720, endTime=720)
    ]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["human_summary"] == (
        "'Lights' holds Fan Port (Port 1) off around the clock. Currently enabled."
    )
    # "runs continuously" rather than _rule_window_str's "always active": a zero-length
    # window is now answered by the same helper as every other 24/7 signal, which also
    # collapses two of the three phrasings the tool used for one state.
    assert data["rules"][0]["window"] == "runs continuously"
    assert data["schedule"]["mode"] == "continuous"
    assert data["schedule"]["begin_time"] is None


async def test_off_rule_names_every_port_it_governs(ai_plus_client):
    """CLAUDE.md: never "its ports" when the response already holds the names."""
    device = copy.deepcopy(AI_PLUS_DEVICE)
    device["zoneId"] = "America/Chicago"
    device["deviceInfo"]["ports"] = [
        {"port": 1, "portName": "Intake", "speak": 0, "portsLoad": 0},
        {"port": 2, "portName": "Heater", "speak": 0, "portsLoad": 0},
    ]
    ai_plus_client.get_devices.return_value = [device]
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=1, grouptDevType=3)  # ports 1 and 2
    ]
    summary = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))["human_summary"]
    assert summary.startswith("'Lights' holds Intake (Port 1), Heater (Port 2) off")


async def test_unknown_on_time_switch_still_fails_safe_to_continuous(ai_plus_client):
    """An unrecognised toggle value must read as 24/7, not as a schedule the device may not
    be keeping. `== 1` would have silently changed this."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=2, beginTime=540, endTime=1020,
                       switchTime=127, onTimeSwitch=2)
    ]
    _assert_all_three_agree_continuous(
        json.loads(await get_advance_automation(AI_PLUS_CODE, "9001")),
        "'Lights' runs continuously at speed 7, currently enabled.",
    )


# ============ Multi-rule programs: the shape the fixtures never had ============
#
# `runs_247` reading `any()` across port groups collapsed every heterogeneous program to
# "continuous" and blanked its times, while its own rules[].window kept listing real clock
# windows. Four of the five real automations in the golden capture regressed, including
# 'Flower' — a 12/12 photoperiod. Zero tests caught it, because every multi-group fixture in
# the suite uses a uniform switchTime, which makes `any` and `all` indistinguishable.


def _program(switch_times, *, mode=2, on_time_switch=0, begin=540, end=1260):
    """One automation, several port-group rules, each with its own switchTime."""
    return [
        _ai_plus_entry(
            advId=7000 + i, advName="Flower", currentMode=mode, grouptDevType=1 << i,
            beginTime=begin, endTime=end, switchTime=sw, onTimeSwitch=on_time_switch,
            groupNums=1, sortType=6, subNumber=i, subNumberSort=i,
        )
        for i, sw in enumerate(switch_times)
    ]


async def test_one_continuous_sub_rule_does_not_blank_the_programs_schedule(ai_plus_client):
    """'Flower' in the capture: seven windowed sub-rules plus one 24/7. The program is
    scheduled — a grower told their flower lights run around the clock intervenes in a
    photoperiod that was correct."""
    ai_plus_client.get_advance_automations.return_value = _program(
        [127, 127, 127, 127, 255, 127, 127, 127]
    )
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "7000"))
    assert data["schedule"]["mode"] == "scheduled"
    assert data["schedule"]["begin_time"] == "09:00"
    assert data["schedule"]["end_time"] == "21:00"
    # …and the schedule block must agree with the windows listed beneath it.
    assert data["rules"][0]["window"] == f"09:00–21:00{_TZ}"


async def test_a_wholly_continuous_program_is_still_continuous(ai_plus_client):
    """The mirror: every sub-rule 24/7 means the program is."""
    ai_plus_client.get_advance_automations.return_value = _program([255, 255, 255])
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "7000"))
    assert data["schedule"]["mode"] == "continuous"
    assert data["schedule"]["begin_time"] is None
    assert len(data["rules"]) == 3
    assert all(r["window"] == "runs continuously" for r in data["rules"])


async def test_multi_group_human_summary_and_schedule_agree(ai_plus_client):
    """The multi-group summary branch was executed 13 times by the suite and asserted by
    nothing — hard-coding its schedule suffix to "" killed zero tests. That is the branch
    the `any()` regression broke, which is why it broke silently."""
    ai_plus_client.get_advance_automations.return_value = _program([127, 127, 255])
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "7000"))
    summary = data["human_summary"]
    # Asserted in parts, not as one exact string: this branch has a pre-existing misplaced
    # period ("…at varying speeds. from 09:00…") that predates this PR and belongs to #341.
    # Pinning the broken sentence would make fixing it look like a regression; pinning the
    # window's presence still kills the mutant that drops the schedule suffix.
    assert summary.startswith("'Flower' controls Fan Port (Port 1), Light (Port 2), Port 3")
    assert f"from 09:00 to 21:00{_TZ}" in summary
    assert summary.endswith("Currently enabled.")
    assert data["schedule"]["mode"] == "scheduled"


async def test_multi_group_continuous_summary_carries_no_window(ai_plus_client):
    ai_plus_client.get_advance_automations.return_value = _program([255, 255])
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "7000"))
    assert data["human_summary"] == (
        "'Flower' controls Fan Port (Port 1), Light (Port 2) at varying speeds."
        " Currently enabled."
    )
    assert "09:00" not in data["human_summary"]
    assert data["schedule"]["mode"] == "continuous"


# ---- control and window are both read aloud, so they must not disagree ----


async def test_rule_control_and_window_agree_under_the_continuous_toggle(ai_plus_client):
    """onTimeSwitch=1 with bit 7 clear: the decoder appends a window the toggle overrides.
    Reconciling only `window` moved #329's contradiction inside one rule object — Claude
    would read "every day 09:00–17:00" and "runs continuously" in the same breath."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=6, cycleOn=600, cycleOff=1200,
                       beginTime=540, endTime=1020, switchTime=127, onTimeSwitch=1)
    ]
    rule = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))["rules"][0]
    assert rule["window"] == "runs continuously"
    assert rule["control"] == (
        "cycle 10 min on / 20 min off; speed 0 (off)–7; runs continuously"
    )
    assert "09:00" not in rule["control"]


async def test_rule_control_is_untouched_when_the_toggle_is_off(ai_plus_client):
    """The common path must not move: with the toggle off, control is the decoder's own
    string, byte for byte."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=6, cycleOn=600, cycleOff=1200,
                       beginTime=540, endTime=1020, switchTime=127, onTimeSwitch=0)
    ]
    rule = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))["rules"][0]
    assert rule["control"] == (
        "cycle 10 min on / 20 min off; speed 0 (off)–7; every day 09:00–17:00"
    )
    assert rule["window"] == f"09:00–17:00{_TZ}"


async def test_the_programs_own_first_rule_decides_24_7(ai_plus_client):
    """`schedule` reports begin_time, end_time and the toggle from the FIRST rule, so the
    24/7 flag has to come from that same rule or the four fields describe different things.
    `all()` over every group looks equivalent on real data — every captured program that
    has a 24/7 sub-rule has it in a later position — so this pins the difference
    explicitly rather than leaving the two interchangeable."""
    ai_plus_client.get_advance_automations.return_value = _program([255, 127, 127])
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "7000"))
    # First rule is 24/7 → the program's schedule block is continuous, matching the times
    # it would otherwise have reported from that same rule. `all()` would say "scheduled".
    assert data["schedule"]["mode"] == "continuous"
    assert data["schedule"]["begin_time"] is None
    assert data["rules"][0]["window"] == "runs continuously"
    # …and the OTHER rules keep their own windows. Substituting the program-level answer
    # here relabelled every clocked sub-rule as 24/7 — the harm this reconciliation exists
    # to prevent, displaced from `schedule` into the rule list.
    assert data["rules"][1]["window"] == f"09:00–21:00{_TZ}"
    assert data["rules"][2]["window"] == f"09:00–21:00{_TZ}"


async def test_the_continuous_toggle_is_per_rule_not_per_program(ai_plus_client):
    """A grower puts ONE port on Continuous 24H/7D. The golden capture proves the field is
    per-sub-rule — 'Clone Transplant' sets it on one of five rules — but the rule list read
    rule 0's toggle for every rule, so the other ports were reported as running 24/7 too.
    `main` was wrong once here, in the harmless direction; this was wrong twice, in the
    direction that has a grower intervening in a photoperiod that was already correct."""
    entries = _program([127, 127, 127])
    entries[0]["onTimeSwitch"] = 1  # only the first rule is on the Continuous toggle
    ai_plus_client.get_advance_automations.return_value = entries
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "7000"))

    assert data["rules"][0]["window"] == "runs continuously"
    assert data["rules"][0]["control"].endswith("runs continuously")
    for i in (1, 2):
        assert data["rules"][i]["window"] == f"09:00–21:00{_TZ}", f"rule {i}"
        assert data["rules"][i]["control"].endswith("every day 09:00–21:00"), f"rule {i}"


async def test_multi_group_control_is_reconciled_per_rule(ai_plus_client):
    """Passing port_groups[0] to the control reconciler instead of each rule's own group
    left every later rule unreconciled — control said "every day 09:00–21:00" beside a
    window of "runs continuously"."""
    entries = _program([255, 127], mode=6)
    for e in entries:
        e["onTimeSwitch"] = 1
        e["cycleOn"], e["cycleOff"] = 600, 1200
    ai_plus_client.get_advance_automations.return_value = entries
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "7000"))
    assert len(data["rules"]) == 2
    for i, rule in enumerate(data["rules"]):
        assert rule["window"] == "runs continuously", f"rule {i}"
        assert rule["control"] == (
            "cycle 10 min on / 20 min off; speed 0 (off)–7; runs continuously"
        ), f"rule {i}"


@pytest.mark.parametrize("begin,end,ghost", [
    (65535, 65535, "12:15"),   # both sentinels — also a zero-length window
    (540, 65535, "12:15"),     # ONE sentinel: only the unreadable-window signal catches it
    (255, 1020, "04:15"),      # the other sentinel, on the other end
])
async def test_unreadable_window_is_continuous_everywhere(ai_plus_client, begin, end, ghost):
    """Sentinel times with no continuous flag. `_format_schedule_time` knows 255 and 65535
    are sentinels; `_fmt_hhmm`, which the decoder uses, does not — it renders 65535 as a
    fabricated 12:15 and 255 as 04:15. Treating an unreadable window as 24/7 keeps those
    invented clock times out of every grower-facing string.

    The mismatched cases matter: with both ends equal, the zero-length signal catches it and
    the unreadable-window check never runs — deleting that check passed all 1724 tests."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=6, cycleOn=600, cycleOff=1200,
                       beginTime=begin, endTime=end, switchTime=127, onTimeSwitch=0)
    ]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["schedule"]["mode"] == "continuous"
    assert data["schedule"]["begin_time"] is None
    assert data["rules"][0]["window"] == "runs continuously"
    assert data["rules"][0]["control"].endswith("runs continuously")
    assert ghost not in data["human_summary"]
    assert ghost not in data["rules"][0]["control"]


# ============ Signal × consumer: every signal checked on every field ============
#
# QA walked the four signals against the three consumers and found exactly one hole: the
# zero-length window was never asserted on `rules[].control`. Removing that signal from
# `_reconciled_control` alone passed all 1726 tests, because the only degenerate-window test
# used an Off rule — whose control is the bare word "off", so there is no clause to
# contradict. A signal covered on one consumer is not covered on the others.


@pytest.mark.parametrize("mode,expect_prefix", [
    (6, "cycle 10 min on / 20 min off; speed 0 (off)–7; "),
    (2, "runs at set speed; speed 7; "),
])
async def test_degenerate_window_reconciles_control_too(ai_plus_client, mode, expect_prefix):
    """A rule whose control DOES carry a schedule clause. Off rules cannot see this."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=mode, cycleOn=600, cycleOff=1200,
                       beginTime=720, endTime=720, switchTime=127, onTimeSwitch=0)
    ]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["rules"][0]["control"] == f"{expect_prefix}runs continuously"
    assert "12:00" not in data["rules"][0]["control"]
    assert data["rules"][0]["window"] == "runs continuously"
    assert data["schedule"]["mode"] == "continuous"


@pytest.mark.parametrize("mode", [1, 99])
async def test_off_and_unknown_control_survive_reconciliation(ai_plus_client, mode):
    """`_reconciled_control`'s suffix guard is what stops it mangling a control that has no
    schedule clause. Neither Off ("off") nor unknown was asserted, so dropping the guard
    changed twelve outputs and failed nothing."""
    ai_plus_client.get_advance_automations.return_value = [
        _ai_plus_entry(currentMode=mode, beginTime=540, endTime=1020,
                       switchTime=127, onTimeSwitch=1)
    ]
    control = json.loads(
        await get_advance_automation(AI_PLUS_CODE, "9001")
    )["rules"][0]["control"]
    expected = "off" if mode == 1 else _UNRECOGNIZED
    assert control == expected, "a control with no schedule clause must be left alone"


# ---- the day mask has to reach a field Claude is told to read ----


async def test_window_carries_the_day_mask(ai_plus_client):
    """For an Off rule the decoded `control` is the bare word "off", so `window` is the only
    rule-level field that can carry a schedule. Without the day prefix, "Mon–Fri" existed in
    exactly one field of the whole response — and the docs tell Claude to read
    `control` + `window`, the two that lacked it."""
    ai_plus_client.get_advance_automations.return_value = [_scheduled_off(switchTime=31)]
    rule = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))["rules"][0]
    assert rule["control"] == "off"
    assert rule["window"] == f"Mon–Fri 22:00–06:00{_TZ}"


@pytest.mark.parametrize("mask,expected", [
    (127, "22:00–06:00"),            # every day stays implicit — the default
    (31, "Mon–Fri 22:00–06:00"),
    (37, "Mon, Wed, Sat 22:00–06:00"),
    (64, "Sun 22:00–06:00"),
    (0, "22:00–06:00"),              # no days named: say nothing rather than guess
])
async def test_window_day_prefix(ai_plus_client, mask, expected):
    ai_plus_client.get_advance_automations.return_value = [_scheduled_off(switchTime=mask)]
    rule = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))["rules"][0]
    assert rule["window"] == f"{expected}{_TZ}"


async def test_a_window_with_no_named_days_keeps_its_preposition(ai_plus_client):
    """A zero or missing day mask leaves the clause starting on a digit. "during" restores
    the preposition without asserting which days the rule runs."""
    ai_plus_client.get_advance_automations.return_value = [_scheduled_off(switchTime=0)]
    data = json.loads(await get_advance_automation(AI_PLUS_CODE, "9001"))
    assert data["human_summary"] == (
        f"'Lights' holds Fan Port (Port 1) off during 22:00–06:00{_TZ}. Currently enabled."
    )


async def test_multi_group_summary_is_one_sentence(ai_plus_client):
    """The period sat before the schedule suffix, so it read as two sentences fused at a
    lowercase "from" — which is what a grower hears for four of the six real automations."""
    ai_plus_client.get_advance_automations.return_value = _program([127, 127])
    summary = json.loads(await get_advance_automation(AI_PLUS_CODE, "7000"))["human_summary"]
    assert summary == (
        "'Flower' controls Fan Port (Port 1), Light (Port 2) at varying speeds"
        f" from 09:00 to 21:00{_TZ}. Currently enabled."
    )


# ============ #328: VPD rules decoded from sensorModeData ============
#
# Captured live on an AI+ (devType 20, firmware 12.8.26) on 2026-12-13 by editing one
# app-made VPD program six times and reading getGroups after each edit. The app showed
# the settings in the comment; the array is what the controller stored.

def _app_vpd_rule(smd: str, *, on=10, off=0, count=1):
    return {
        "currentMode": groups_mode_code(NEW, "vpd"), "onSpeed": on, "offSpeed": off,
        "lowVpd": 0, "highVpd": 0, "lowVpdSwitch": 0, "highVpdSwitch": 0,
        "targetVpdSwitch": 0, "settingMode": 0, "targetVpd": 0, "vpdTrans": 0,
        "sensorModeDataNum": count, "sensorModeData": smd,
    }


@pytest.mark.parametrize("smd,on,off,expected", [
    # trigger, high 1.5 on, low 1.1 on, 0-10, transition 0.0
    ("[3, 15, 10, 0, 0, 0, 0, 0, 15, 0, 11]", 10, 0,
     "VPD: on above 1.5 or below 1.1 kPa; speed 0 (off)–10"),
    # trigger, both switches off (values 1.2 / 0.9 kept)
    ("[3, 12, 10, 0, 0, 0, 0, 0, 12, 0, 9]", 10, 0,
     "VPD: every trigger switched off; speed 0 (off)–10"),
    # trigger, high 1.4 on, low 0.6 on, 2-7, transition 0.5
    ("[3, 15, 10, 5, 0, 0, 0, 0, 14, 0, 6]", 7, 2,
     "VPD: on above 1.4 or below 0.6 kPa; VPD transition 0.5 kPa; speed 2–7"),
    # target 1.3, 0-8 (trigger values stay stored underneath)
    ("[3, 47, 10, 0, 0, 0, 13, 0, 14, 0, 6]", 8, 0,
     "VPD: hold at 1.3 kPa; speed 0 (off)–8"),
    # trigger, high OFF (1.6 kept), low 0.7 on
    ("[3, 14, 10, 0, 0, 0, 13, 0, 16, 0, 7]", 10, 0,
     "VPD: on below 0.7 kPa; speed 0 (off)–10"),
    # trigger, high 1.5 on, low OFF (1.1 kept)
    ("[3, 13, 10, 0, 0, 0, 13, 0, 15, 0, 11]", 10, 0,
     "VPD: on above 1.5 kPa; speed 0 (off)–10"),
])
def test_app_vpd_rule_decodes_from_sensor_mode_data(smd, on, off, expected):
    decoded = _decode_rule(_app_vpd_rule(smd, on=on, off=off), controller_type=NEW)
    assert decoded["mode"] == "vpd"
    assert decoded["control"].startswith(expected)
    assert _RULE_SET_ELSEWHERE not in decoded["control"]


def test_app_vpd_rule_accepts_a_list_as_well_as_a_string():
    entry = _app_vpd_rule("[]")
    entry["sensorModeData"] = [3, 13, 10, 0, 0, 0, 0, 0, 15, 0, 11]
    assert "VPD: on above 1.5 kPa" in _decode_rule(entry, controller_type=NEW)["control"]


@pytest.mark.parametrize("smd,count", [
    ("[3, 15, 10, 0, 0, 0, 0, 0, 15, 0, 11]", 2),     # count does not match the records
    ("[4, 15, 10, 0, 0, 0, 0, 0, 15, 0, 11]", 1),     # a sensor code never captured
    ("[3, 79, 10, 0, 0, 0, 0, 0, 15, 0, 11]", 1),     # an unmapped flag bit (64)
    ("[3, 11, 10, 0, 0, 0, 0, 0, 15, 0, 11]", 1),     # the always-set bit 2 missing
    ("[3, 15, 10, 0, 0, 0, 0, 0, 15, 0]", 1),         # wrong length
    ("not json", 1),
    ('[3, "15", 10, 0, 0, 0, 0, 0, 15, 0, 11]', 1),   # a non-int value
])
def test_unrecognised_sensor_mode_data_keeps_the_cautious_wording(smd, count):
    control = _decode_rule(_app_vpd_rule(smd, count=count), controller_type=NEW)["control"]
    assert f"VPD ({_RULE_SET_ELSEWHERE})" in control


@pytest.mark.parametrize("smd", [
    "[3, 15, 11, 0, 0, 0, 0, 0, 15, 0, 11]",   # position 2 not the captured 10
    "[3, 15, 10, 0, 0, 4, 0, 0, 15, 0, 11]",   # an unmapped position set
])
def test_unmapped_positions_are_flagged_not_dropped(smd):
    control = _decode_rule(_app_vpd_rule(smd), controller_type=NEW)["control"]
    assert "VPD: on above 1.5 or below 1.1 kPa" in control
    assert "other settings I can't read yet" in control


def test_legacy_controller_never_reads_sensor_mode_data():
    entry = _app_vpd_rule("[3, 15, 10, 0, 0, 0, 0, 0, 15, 0, 11]")
    entry["currentMode"] = groups_mode_code(LEGACY, "vpd")
    control = _decode_rule(entry, controller_type=LEGACY)["control"]
    assert "on above 1.5" not in control


def test_named_vpd_fields_still_win_over_sensor_mode_data():
    entry = _app_vpd_rule("[3, 15, 10, 0, 0, 0, 0, 0, 15, 0, 11]")
    entry.update({"highVpdSwitch": 1, "highVpd": 13})
    control = _decode_rule(entry, controller_type=NEW)["control"]
    assert "VPD: on above 1.3 kPa" in control


# ============ #328: Auto rules and ON durations from sensorModeData ============
#
# Captured live on the same AI+ program, 2026-12-13, switched to AUTO and edited one
# setting group at a time. Three 11-int records: temperature F, temperature C, humidity.

def _app_auto_rule(smd: str, *, on=10, off=0, count=3, **extra):
    entry = {
        "currentMode": groups_mode_code(NEW, "auto"), "onSpeed": on, "offSpeed": off,
        "autoHighTempSwitch": 0, "autoLowTempSwitch": 0,
        "autoHighHumiSwitch": 0, "autoLowHumiSwitch": 0,
        "targetTempSwitch": 0, "targetHumiSwitch": 0, "settingMode": 0,
        "sensorModeDataNum": count, "sensorModeData": smd,
    }
    entry.update(extra)
    return entry


_ROUND_A = ("[0, 13, 5, 0, 0, 0, 32, 0, 81, 0, 61, 1, 13, 5, 0, 0, 0, 0, 0, 27, 0, 16, "
            "2, 14, 5, 0, 0, 0, 0, 0, 71, 0, 43]")
_ROUND_B = ("[0, 14, 5, 0, 0, 0, 32, 0, 82, 0, 62, 1, 14, 5, 0, 0, 0, 0, 0, 28, 0, 17, "
            "2, 13, 5, 0, 0, 0, 0, 0, 72, 0, 44]")
_ROUND_C = ("[0, 14, 5, 3, 2, 0, 32, 0, 82, 0, 62, 1, 14, 5, 2, 1, 0, 0, 0, 28, 0, 17, "
            "2, 13, 5, 4, 5, 0, 0, 0, 72, 0, 44]")
_ROUND_C2 = ("[0, 22, 5, 3, 2, 0, 32, 0, 82, 0, 62, 1, 22, 5, 2, 1, 0, 0, 0, 28, 0, 17, "
             "2, 21, 5, 4, 5, 0, 0, 0, 72, 0, 44]")
_ROUND_D = ("[0, 54, 5, 3, 2, 0, 32, 0, 82, 0, 62, 1, 54, 5, 2, 1, 0, 0, 0, 28, 0, 17, "
            "2, 53, 5, 4, 5, 0, 56, 0, 72, 0, 44]")


@pytest.mark.parametrize("smd,on,off,expected", [
    # high temp 81 on, low temp off (61 kept); high RH off (71 kept), low RH 43 on
    (_ROUND_A, 10, 0,
     "temperature: on above 81°F; humidity: on below 43%; speed 0 (off)–10"),
    # flipped: low temp 62 on, high RH 72 on, 1-9
    (_ROUND_B, 9, 1,
     "temperature: on below 62°F; humidity: on above 72%; speed 1–9"),
    # transition selected: temp transition 3 F, RH transition 4 % (buffers stored, unused)
    (_ROUND_C, 9, 1,
     "temperature: on below 62°F; humidity: on above 72%; temperature transition 3°F; "
     "humidity transition 4%; speed 1–9"),
    # buffer selected: temp buffer 2 F, RH buffer 5 %
    (_ROUND_C2, 9, 1,
     "temperature: on below 62°F; humidity: on above 72%; temperature buffer 2°F; "
     "humidity buffer 5%; speed 1–9"),
    # target mode, humidity only (temperature target parked at the 32 F rail)
    (_ROUND_D, 9, 1,
     "humidity: hold at 56%; temperature buffer 2°F; humidity buffer 5%; speed 1–9"),
])
def test_app_auto_rule_decodes_from_sensor_mode_data(smd, on, off, expected):
    decoded = _decode_rule(_app_auto_rule(smd, on=on, off=off), controller_type=NEW)
    assert decoded["mode"] == "auto"
    assert decoded["control"].startswith(expected)
    assert _RULE_SET_ELSEWHERE not in decoded["control"]


def test_auto_direction_is_reported_only_for_a_single_sensor():
    one_sensor = ("[0, 13, 5, 0, 0, 0, 32, 0, 81, 0, 61, 1, 13, 5, 0, 0, 0, 0, 0, 27, 0, 16, "
                  "2, 12, 5, 0, 0, 0, 0, 0, 71, 0, 43]")
    assert _decode_rule(_app_auto_rule(one_sensor), controller_type=NEW)["direction"] == "on_above"
    assert _decode_rule(_app_auto_rule(_ROUND_A), controller_type=NEW)["direction"] is None


def test_auto_falls_back_to_celsius_only_when_fahrenheit_is_absent():
    smd = "[1, 13, 5, 0, 0, 0, 0, 0, 27, 0, 16, 2, 12, 5, 0, 0, 0, 0, 0, 71, 0, 43]"
    control = _decode_rule(_app_auto_rule(smd, count=2), controller_type=NEW)["control"]
    assert "temperature: on above 27°C" in control


def test_auto_with_every_trigger_off_says_so():
    smd = ("[0, 12, 5, 0, 0, 0, 32, 0, 81, 0, 61, 1, 12, 5, 0, 0, 0, 0, 0, 27, 0, 16, "
           "2, 12, 5, 0, 0, 0, 0, 0, 71, 0, 43]")
    control = _decode_rule(_app_auto_rule(smd), controller_type=NEW)["control"]
    assert control.startswith("auto: every trigger switched off")


@pytest.mark.parametrize("smd,count", [
    (_ROUND_A, 2),                                               # count mismatch
    ("[3, 15, 10, 0, 0, 0, 0, 0, 15, 0, 11]", 1),               # VPD record in auto mode
    ("[0, 13, 5, 0, 0, 0, 32, 0, 81, 0, 61, 0, 13, 5, 0, 0, 0, 32, 0, 81, 0, 61]", 2),  # dup
    ("[9, 13, 5, 0, 0, 0, 32, 0, 81, 0, 61]", 1),               # unknown sensor code
])
def test_unrecognised_auto_records_keep_the_cautious_wording(smd, count):
    control = _decode_rule(_app_auto_rule(smd, count=count), controller_type=NEW)["control"]
    assert f"auto ({_RULE_SET_ELSEWHERE})" in control


def test_temperature_record_in_vpd_mode_is_not_decoded():
    entry = _app_vpd_rule("[0, 13, 5, 0, 0, 0, 32, 0, 81, 0, 61]")
    assert f"VPD ({_RULE_SET_ELSEWHERE})" in _decode_rule(entry, controller_type=NEW)["control"]


def test_vpd_buffer_selected_is_shown():
    # Round E: VPD trigger 1.5 / 1.1, buffer selected at 0.2 kPa
    entry = _app_vpd_rule("[3, 23, 10, 0, 2, 0, 0, 0, 15, 0, 11]")
    control = _decode_rule(entry, controller_type=NEW)["control"]
    assert control.startswith("VPD: on above 1.5 or below 1.1 kPa; VPD buffer 0.2 kPa")


@pytest.mark.parametrize("selected,min_t,max_t,expected", [
    (2, 5, 7, "runs at most 7 min per trigger"),       # round E: MAX selected
    (1, 5, 7, "stays on at least 5 min per trigger"),
    (1, 90, 0, "stays on at least 1 h 30 min per trigger"),
    (2, 0, 120, "runs at most 2 h per trigger"),
])
def test_on_duration_is_decoded(selected, min_t, max_t, expected):
    entry = _app_vpd_rule("[3, 15, 10, 0, 0, 0, 0, 0, 15, 0, 11]")
    entry.update({"isOnMinMaxTime": selected, "onMinTime": min_t, "onMaxTime": max_t})
    assert expected in _decode_rule(entry, controller_type=NEW)["control"]


@pytest.mark.parametrize("selected,min_t,max_t", [
    (1, 0, 7),      # MIN selected but zero: the restored default
    (2, 5, 0),
    (0, 5, 7),      # unknown selector
    (None, 5, 7),
])
def test_on_duration_absent_or_zero_adds_nothing(selected, min_t, max_t):
    entry = _app_vpd_rule("[3, 15, 10, 0, 0, 0, 0, 0, 15, 0, 11]")
    entry.update({"isOnMinMaxTime": selected, "onMinTime": min_t, "onMaxTime": max_t})
    assert "per trigger" not in _decode_rule(entry, controller_type=NEW)["control"]


def test_on_duration_is_new_framework_only():
    entry = _inactive_auto(currentMode=groups_mode_code(LEGACY, "auto"))
    entry.update({"isOnMinMaxTime": 2, "onMaxTime": 7})
    assert "per trigger" not in _decode_rule(entry, controller_type=LEGACY)["control"]


# ============ Writing app-made rules back into sensorModeData (2026-12-13) ============
# Each expected string below is what the live AI+ stored after the write, and what the
# grower confirmed in the app: round 1 (VPD high 1.5 -> 1.6), round 2 (VPD -> Auto with
# high temp 81 and low humidity 43). Round E is the app's own buffer capture.

from ac_infinity_mcp.automation import (  # noqa: E402
    _uses_sensor_mode_data,
    _write_sensor_mode_data,
)

_APP_VPD = "[3, 15, 10, 0, 0, 0, 0, 0, 15, 0, 11]"
_NF = ControllerType.NEW_FRAMEWORK


def _app_vpd_entry(**over):
    fields = dict(currentMode=8, sensorModeDataNum=1, sensorModeData=_APP_VPD,
                  onSpeed=10, advName="Humidifer", isOn=0)
    fields.update(over)
    return _ai_plus_entry(**fields)


def test_smd_write_in_place_matches_live_round_1():
    body = _app_vpd_entry()
    _write_sensor_mode_data(body, "vpd", fresh=False, control_style=None, vpd_high=1.6)
    assert body["sensorModeData"] == "[3, 15, 10, 0, 0, 0, 0, 0, 16, 0, 11]"
    assert body["sensorModeDataNum"] == 1


def test_smd_write_fresh_auto_matches_live_round_2_flags_and_decode():
    body = _app_vpd_entry(currentMode=3)
    _write_sensor_mode_data(body, "auto", fresh=True, control_style="trigger",
                            temp_high_f=81, humidity_low=43)
    recs = json.loads(body["sensorModeData"])
    assert body["sensorModeDataNum"] == 3
    assert [recs[i] for i in (0, 1, 11, 12, 22, 23)] == [0, 13, 1, 13, 2, 14]
    assert recs[8] == 81 and recs[19] == 27 and recs[32] == 43
    control = _decode_rule(body, controller_type=_NF)["control"]
    assert control.startswith("temperature: on above 81°F; humidity: on below 43%")


def test_smd_write_buffer_matches_app_round_e():
    body = _app_vpd_entry()
    _write_sensor_mode_data(body, "vpd", fresh=False, control_style=None, vpd_buffer=0.2)
    assert body["sensorModeData"] == "[3, 23, 10, 0, 2, 0, 0, 0, 15, 0, 11]"


def test_smd_write_band_choice_is_program_wide():
    body = _app_vpd_entry(currentMode=3)
    _write_sensor_mode_data(body, "auto", fresh=True, control_style="trigger",
                            humidity_high=70, humidity_buffer=5)
    recs = json.loads(body["sensorModeData"])
    for flags in (recs[1], recs[12], recs[23]):
        assert flags & 0x10 and not flags & 0x08


def test_smd_write_target_sets_and_trigger_clears_target_mode_everywhere():
    body = _app_vpd_entry(currentMode=3)
    _write_sensor_mode_data(body, "auto", fresh=True, control_style=None, humidity_target=56)
    recs = json.loads(body["sensorModeData"])
    assert all(recs[i] & 0x20 for i in (1, 12, 23)) and recs[28] == 56
    assert "humidity: hold at 56%" in _decode_rule(body, controller_type=_NF)["control"]
    _write_sensor_mode_data(body, "auto", fresh=False, control_style="trigger",
                            humidity_high=70)
    recs = json.loads(body["sensorModeData"])
    assert not any(recs[i] & 0x20 for i in (1, 12, 23))


def test_smd_write_refuses_unrecognised_records():
    body = _app_vpd_entry(sensorModeData="[3, 15, 10]")
    with pytest.raises(ValueError):
        _write_sensor_mode_data(body, "vpd", fresh=False, control_style=None, vpd_high=1.6)


@pytest.mark.parametrize("entry,ctype,expected", [
    (_app_vpd_entry(), _NF, True),
    (_app_vpd_entry(), ControllerType.LEGACY, False),
    (_app_vpd_entry(highVpdSwitch=1, highVpd=15), _NF, False),
    (_app_vpd_entry(currentMode=1), _NF, False),
    (_ai_plus_entry(), _NF, False),
])
def test_uses_sensor_mode_data(entry, ctype, expected):
    assert _uses_sensor_mode_data(entry, ctype) is expected


async def test_update_app_made_rule_writes_sensor_mode_data_only(ai_plus_client):
    ai_plus_client.get_advance_automations.return_value = [_app_vpd_entry()]
    result = json.loads(await update_automation_rule(
        AI_PLUS_CODE, "Humidifer", [1], vpd_high=1.6, dry_run=False))
    assert "error" not in result, result
    sent = ai_plus_client.update_advance_automation.call_args.args[1]
    assert sent["sensorModeData"] == "[3, 15, 10, 0, 0, 0, 0, 0, 16, 0, 11]"
    assert sent["currentMode"] == 8
    assert "highVpd" not in sent and "highVpdSwitch" not in sent


async def test_update_app_made_rule_switches_vpd_to_auto(ai_plus_client):
    ai_plus_client.get_advance_automations.return_value = [_app_vpd_entry()]
    result = json.loads(await update_automation_rule(
        AI_PLUS_CODE, "Humidifer", [1], mode="auto", control_style="trigger",
        temp_high_f=81, humidity_low=43, dry_run=False))
    assert "error" not in result, result
    sent = ai_plus_client.update_advance_automation.call_args.args[1]
    assert sent["currentMode"] == 3 and sent["sensorModeDataNum"] == 3
    assert "on above 81°F" in result["rule"]["control"]


async def test_update_app_made_rule_refuses_other_modes(ai_plus_client):
    ai_plus_client.get_advance_automations.return_value = [_app_vpd_entry()]
    result = json.loads(await update_automation_rule(
        AI_PLUS_CODE, "Humidifer", [1], mode="cycle", cycle_on_minutes=5,
        cycle_off_minutes=5, dry_run=False))
    assert "set up in the AC Infinity app" in result["error"]
    ai_plus_client.update_advance_automation.assert_not_called()
