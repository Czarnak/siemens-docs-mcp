"""Turns matched advisories into the text an agent gets."""
from __future__ import annotations

import re
import time
from collections.abc import Sequence

from siemens_docs_mcp.advisory_index import Snapshot
from siemens_docs_mcp.advisory_match import Device, Found, Match, Report
from siemens_docs_mcp.firmware import Affected

MAX_DETAILED = 20  # advisories with fixes and workarounds; the rest get one line each
_MAX_REMEDY_CHARS = 300
_MAX_NAME_CHARS = 70  # names from the catalog are whole descriptions
_NO_FIX = {"none_available": "no fix available yet", "no_fix_planned": "no fix planned"}


def _count(number: int, noun: str) -> str:
    if number == 1:
        return f"1 {noun}"
    return f"{number} {noun[:-1]}ies" if noun.endswith("y") else f"{number} {noun}s"


def _apply(number: int) -> str:
    return f"{_count(number, 'advisory')} {'applies' if number == 1 else 'apply'}"


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[:limit].rsplit(' ', 1)[0]} ..."


def _range(match: Match) -> str:
    """The affected versions without the notation's prefix: "vers:intdot/<2.9.9" becomes "<2.9.9"."""
    ranges = [re.sub(r"^vers:\w+/", "", text) for text in match.versions]
    return "; ".join("all versions" if text == "*" else text.replace("|", " ") for text in ranges)


def _title(device: Device) -> str:
    return f"{device.product}, firmware {device.firmware_text}" if device.firmware_text else device.product


def _source(snapshot: Snapshot) -> str:
    checked = time.strftime("%Y-%m-%d", time.gmtime(snapshot.checked_at))
    lines = [f"> Source: Siemens ProductCERT, {len(snapshot.advisories)} advisories, checked {checked}"]
    if snapshot.outdated:
        lines.append(f"> Warning: this data may be outdated, because the update failed. {snapshot.outdated}")
    if snapshot.missing:
        lines.append(f"> Warning: {len(snapshot.missing)} could not be read and are not included: "
                     f"{', '.join(snapshot.missing[:10])}{', ...' if len(snapshot.missing) > 10 else ''}")
    return "\n".join(lines)


def _line(match: Match) -> str:
    score = f"{match.score:.1f}" if match.score is not None else "no score"
    return f"{match.advisory.id} ({score}) {match.advisory.title}"


def _details(number: int, match: Match) -> str:
    lines = [f"{number}. **{_line(match)}**"]
    note = " (found by product family)" if match.found is Found.FAMILY else ""
    lines.append(f"Affected: {_range(match)}{note}")
    if match.cves:
        lines.append(f"{', '.join(match.cves[:8])}{f' and {len(match.cves) - 8} more' if len(match.cves) > 8 else ''}")
    fixes = [_short(text, _MAX_REMEDY_CHARS) for category, text in match.remedies if category == "vendor_fix"]
    fixes += [_NO_FIX[category] for category in dict.fromkeys(c for c, _ in match.remedies) if category in _NO_FIX]
    lines.append(f"Fix: {'; '.join(fixes) or 'not stated'}")
    workarounds = [_short(text, _MAX_REMEDY_CHARS) for category, text in match.remedies if category in ("mitigation", "workaround")]
    if workarounds:
        lines.append(f"Workaround: {'; '.join(workarounds)}")
    lines.append(match.advisory.url)
    return "\n   ".join(lines)


def _by_state(report: Report) -> dict[Affected, list[Match]]:
    return {state: [m for m in report.matches if m.affected is state] for state in Affected}


def _nothing(report: Report) -> str:
    device = report.device
    if report.not_affected:
        return (f"{_count(report.not_affected, 'advisory')} found for this product, but none for firmware "
                f"{device.firmware_text}. Others may name the product in another way.")
    name = f" Siemens calls it \"{_short(report.names[0], _MAX_NAME_CHARS)}\"." if report.names else ""
    return (f"No match found.{name} This does not mean that it is safe: many advisories only name a product or its "
            "family. Try again with a short product name, such as \"Unified Comfort Panels\".")


def _vague(report: Report) -> str:
    return (f'"{report.device.product}" fits {report.too_vague} products, such as {"; ".join(report.names[:8])}. '
            "Use the article number or a more exact name.")


def render_device(report: Report, snapshot: Snapshot) -> str:
    """Everything about one device."""
    title = f"# {_title(report.device)}\n{_source(snapshot)}"
    if report.too_vague:
        return f"{title}\n\n{_vague(report)}"
    if not report.matches:
        return f"{title}\n\n{_nothing(report)}"

    by_name = report.matches[0].found is Found.NAME
    summary = []
    if by_name:
        summary.append(f"Possible matches by product name. Check that they are your device: {'; '.join(report.names)}.")
    elif report.names:
        summary.append(f"Siemens calls it: {'; '.join(report.names)}.")
    states = _by_state(report)
    if states[Affected.YES]:
        every = "" if report.device.firmware else " to every firmware version"
        summary.append(f"{_apply(len(states[Affected.YES]))}{every}.")
    if states[Affected.MAYBE]:
        reason = "the exact firmware version" if report.device.firmware else "the firmware version, which was not given"
        summary.append(f"{_count(len(states[Affected.MAYBE]), 'advisory')} may apply, depending on {reason}.")
    if states[Affected.CHECK]:
        summary.append(f"{_count(len(states[Affected.CHECK]), 'advisory')} to check by hand: the affected versions "
                       "are described in words.")
    if report.not_affected:
        summary.append(f"{_count(report.not_affected, 'more advisory')} for other versions.")
    if report.update:
        summary.append(f"Updating to {report.update.version} resolves {report.update.resolves} of "
                       f"{len(report.matches)}, going by the version ranges.")

    parts = [title, "\n".join(summary)]
    headings = {Affected.YES: "Applies", Affected.MAYBE: "May apply", Affected.CHECK: "Check by hand"}
    number = 0
    for state, heading in headings.items():
        if not states[state]:
            continue
        parts.append(f"## {heading}")
        short = []
        for match in states[state]:
            number += 1
            if number <= MAX_DETAILED:
                parts.append(_details(number, match))
            else:
                short.append(f"{number}. {_line(match)}: affected {_range(match)}. {match.advisory.url}")
        if short:
            parts.append("\n".join(short))
    return "\n\n".join(parts)


def _row(report: Report) -> str:
    device = report.device
    states = _by_state(report)
    certain, open_ones = states[Affected.YES], len(report.matches)
    if report.too_vague:
        note = f"Name fits {report.too_vague} products, use a more exact one"
    elif not report.matches:
        note = "None found for this firmware" if report.not_affected else "No match found"
        if not report.not_affected and report.names:
            note += f" for {_short(report.names[0], _MAX_NAME_CHARS)}"
    else:
        note = f"{report.update.version} resolves {report.update.resolves} of {open_ones}" if report.update else "-"
        if report.matches[0].found is Found.NAME:
            note += " (matched by name)"
    highest = max((m.score for m in report.matches if m.score is not None), default=None)
    cells = [
        device.product, device.firmware_text or "not given", str(len(certain)), str(open_ones - len(certain)),
        f"{highest:.1f}" if highest is not None else "-", note,
    ]
    return f"| {' | '.join(cell.replace('|', '/') for cell in cells)} |"


def _severity(report: Report) -> tuple[float, float]:
    certain = max((m.score or 0 for m in report.matches if m.affected is Affected.YES), default=-1.0)
    return certain, max((m.score or 0 for m in report.matches), default=-1.0)


def render_list(reports: Sequence[Report], snapshot: Snapshot) -> str:
    """One row per device, worst first."""
    rows = [_row(report) for report in sorted(reports, key=_severity, reverse=True)]
    notes = ["Pass a single device to see its advisories, fixes and workarounds."]
    if any(not r.matches and not r.not_affected for r in reports):
        notes.append("\"No match found\" does not mean safe: many advisories only name a product or its family. "
                     "Check these devices again by a short product name.")
    if any(not r.device.firmware for r in reports):
        notes.append("Without a firmware version, most advisories can only be listed as \"may apply\".")
    return "\n\n".join([
        f"# Security advisories for {_count(len(reports), 'device')}\n{_source(snapshot)}",
        "\n".join(["| Device | Firmware | Apply | May apply | Highest score | Update |", "|---|---|---|---|---|---|", *rows]),
        "\n".join(notes),
    ])
