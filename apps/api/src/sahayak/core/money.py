"""Money is stored as integers in minor units (paise), and only turned into text for people."""

from __future__ import annotations

_SYMBOLS = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}


def _group_indian(digits: str) -> str:
    """12345678 -> 1,23,45,678: the last three digits, then pairs."""
    if len(digits) <= 3:
        return digits
    head, tail = digits[:-3], digits[-3:]
    groups: list[str] = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join([*groups, tail])


def format_money(minor: int, currency: str = "INR") -> str:
    """249900 -> '₹2,499'. Paise are shown only when there are some."""
    sign = "-" if minor < 0 else ""
    major, fraction = divmod(abs(minor), 100)
    grouped = _group_indian(str(major)) if currency == "INR" else f"{major:,}"
    symbol = _SYMBOLS.get(currency, f"{currency} ")
    suffix = f".{fraction:02d}" if fraction else ""
    return f"{sign}{symbol}{grouped}{suffix}"
