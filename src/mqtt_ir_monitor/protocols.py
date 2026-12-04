"""IRremote protocol tables and row label fields.

Source: Arduino-IRremote ``src/IRProtocol.h`` (``decode_type_t``) at tags
``v4.7.1`` and ``v4.4.1``. This is the only module that holds protocol numbers
or names (KB ADR-031: all projects use IRremote 4.7.1 IDs).
"""

from typing import Any

EXPECTED_IRREMOTE = "4.7.1"

_COMMON = ["UNKNOWN", "PULSE_WIDTH", "PULSE_DISTANCE", "APPLE", "DENON", "JVC", "LG"]

_AFTER_NEC = [
    "ONKYO",
    "PANASONIC",
    "KASEIKYO",
    "KASEIKYO_DENON",
    "KASEIKYO_SHARP",
    "KASEIKYO_JVC",
    "KASEIKYO_MITSUBISHI",
    "RC5",
    "RC6",
    "RC6A",
    "SAMSUNG",
    "SAMSUNGLG",
    "SAMSUNG48",
    "SHARP",
    "SONY",
    "BANG_OLUFSEN",
    "BOSEWAVE",
    "LEGO_PF",
    "MAGIQUEST",
    "WHYNTER",
]

PROTOCOLS_471: dict[int, str] = dict(
    enumerate(_COMMON + ["NEC", "NEC2"] + _AFTER_NEC + ["MARANTZ", "FAST", "OPENLASIR", "OTHER"])
)

PROTOCOLS_441: dict[int, str] = dict(
    enumerate(_COMMON + ["LG2", "NEC", "NEC2"] + _AFTER_NEC + ["FAST"])
)

_ID_BY_NAME_471 = {name: pid for pid, name in PROTOCOLS_471.items()}

TARGET_DETAIL = "The board does not report IRremote 4.7.1. Protocol numbers can be wrong."


def has_two_meanings(prot: int) -> bool:
    """Return True when the ID has a different name in 4.4.1 and 4.7.1."""
    return PROTOCOLS_441.get(prot) != PROTOCOLS_471.get(prot)


def convert_from_441(prot: int) -> int | None:
    """Return the 4.7.1 ID with the same name as the 4.4.1 ID, or None."""
    if not has_two_meanings(prot):
        return None
    name = PROTOCOLS_441.get(prot)
    return _ID_BY_NAME_471.get(name) if name is not None else None


def meanings(prot: int) -> dict[str, str | None]:
    """Return both names of an ID."""
    return {"4.4.1": PROTOCOLS_441.get(prot), "4.7.1": PROTOCOLS_471.get(prot)}


def is_expected_version(irremote: str | None) -> bool:
    """Return True when the board reports the expected IRremote version."""
    return irremote == EXPECTED_IRREMOTE


def describe(prot: int | None, irremote: str | None) -> dict[str, Any]:
    """Return the label fields of one notification row."""
    version_known = is_expected_version(irremote)
    two = prot is not None and not version_known and has_two_meanings(prot)
    if prot is None:
        label = "-"
    elif version_known:
        label = f"{PROTOCOLS_471.get(prot, f'PROTOCOL_{prot}')} ({prot})"
    elif two:
        old = PROTOCOLS_441.get(prot) or "—"
        new = PROTOCOLS_471.get(prot) or "—"
        label = f"{prot}: {old} (4.4.1) / {new} (4.7.1) · version unknown"
    else:
        name = PROTOCOLS_471.get(prot, f"PROTOCOL_{prot}")
        label = f"{name} ({prot}) · version unknown"
    return {
        "irremote": irremote,
        "version_known": version_known,
        "prot_two_meanings": two,
        "prot_meanings": meanings(prot) if two and prot is not None else None,
        "needs_confirm": two,
        "prot_label": label,
    }


def augment_row(row: dict[str, Any]) -> dict[str, Any]:
    """Add the label fields to a notification row dict (in place) and return it."""
    row.setdefault("prot_name", None)
    row.update(describe(row.get("prot"), row.get("irremote")))
    return row
