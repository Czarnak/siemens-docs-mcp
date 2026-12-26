"""Version ranges, in the spellings that Siemens' advisories use."""
import pytest

from siemens_docs_mcp.firmware import Affected, check, parse_firmware

YES, MAYBE, CHECK, NO = Affected.YES, Affected.MAYBE, Affected.CHECK, Affected.NO


@pytest.mark.parametrize(("versions", "firmware", "expected"), [
    ("vers:all/*", "2.9.7", YES),
    ("All versions", "2.9.7", YES),
    ("vers:intdot/<2.9.9", "2.9.7", YES),
    ("vers:intdot/<2.9.9", "2.9.9", NO),
    ("vers:intdot/<2.9.9", "2.10.0", NO),  # not compared as text or as a decimal number
    ("vers:all/<V2.9.7", "V2.9.7", NO),
    ("< V4.0.1", "FW 4.0.0", YES),
    ("vers:intdot/>=4.0.0|<4.6.1", "3.9.9", NO),
    ("vers:intdot/>=4.0.0|<4.6.1", "4.6.0", YES),
    (">= V2.3.0 and < V2.15.0", "2.14.1", YES),
    (">=V8.00<V8.22", "8.22.0", NO),
    ("<= V3.1.0", "3.1.0", YES),
    ("> V3.1.0", "3.1.0", NO),
    ("vers:intdot/<2.0.0.0", "2.0.0", NO),
    ("All versions < V18 Update 5", "V18 Update 4", YES),
    ("All versions < V18 Update 5", "V18 Update 10", NO),
    ("All versions < V4.8 SP3", "V4.8 SP2 HF4", YES),
    ("< V7.5 SP2 Update 18", "V7.5 SP2 Upd18", NO),
    ("No versions", "2.9.7", NO),
])
def test_exact_firmware(versions, firmware, expected):
    assert check(versions, parse_firmware(firmware)) is expected


@pytest.mark.parametrize(("versions", "expected"), [
    ("<V2.9.7", MAYBE),
    ("<V2.10", YES),
    ("<V2.9", NO),
    (">=V2.9", YES),
    (">=V2.9.2|<V2.9.4", MAYBE),
    (">=V2.10", NO),
    ("vers:all/*", YES),
])
def test_two_part_firmware_stands_for_all_its_patches(versions, expected):
    """TIA Portal shows "V2.9", whichever patch is on the CPU."""
    assert check(versions, parse_firmware("V2.9")) is expected


@pytest.mark.parametrize(("versions", "expected"), [("vers:all/*", YES), ("<V2.9.7", MAYBE), ("No version", NO)])
def test_without_firmware(versions, expected):
    assert check(versions, None) is expected


@pytest.mark.parametrize("versions", [
    "All BIOS versions < V1.0.212N", "< V3.X.17", "All versions with U-Boot < V2016.05RS09", "< 2021-12-16",
    "V15, V15.1 and V16", "All versions < V14.1 SP1 only if web components are used", "< V2.0 and < V3.0",
])
def test_ranges_in_words_are_left_to_a_person(versions):
    assert check(versions, parse_firmware("2.9.7")) is CHECK


@pytest.mark.parametrize("text", ["latest", "2.9.x", "V2.9.7 or later"])
def test_unclear_firmware_is_an_error(text):
    with pytest.raises(ValueError, match="not a firmware version"):
        parse_firmware(text)
