"""MCP server: calculator, unit conversion, date arithmetic, restricted Python expressions.

No network and no file access: nothing here imports os/pathlib or opens sockets.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from mcp.server import MCPServer

from servers.common import register
from servers.safe_eval import safe_eval

mcp = MCPServer("compute")
NAME = "compute"

# unit -> (dimension, factor to SI base unit)
_UNITS: dict[str, tuple[str, float]] = {
    "m": ("length", 1.0), "km": ("length", 1000.0), "cm": ("length", 0.01), "mm": ("length", 0.001),
    "mi": ("length", 1609.344), "ft": ("length", 0.3048), "in": ("length", 0.0254), "yd": ("length", 0.9144),
    "kg": ("mass", 1.0), "g": ("mass", 0.001), "lb": ("mass", 0.45359237), "oz": ("mass", 0.028349523125),
    "l": ("volume", 1.0), "ml": ("volume", 0.001), "gal": ("volume", 3.785411784),
    "s": ("time", 1.0), "min": ("time", 60.0), "h": ("time", 3600.0), "day": ("time", 86400.0),
}
_TEMPS = {"c", "f", "k"}


def _parse_date(value: str, field: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as e:
        raise ValueError(f"{field} must be an ISO date YYYY-MM-DD, got {value!r}") from e


@register(mcp, NAME, destructive=False)
def calculate(expression: str) -> dict[str, Any]:
    """Evaluate a numeric arithmetic expression, e.g. '(19.99 * 3) * 1.08'. Functions: sqrt, round, min, max, abs..."""
    return {"expression": expression, "result": safe_eval(expression, numeric_only=True)}


@register(mcp, NAME, destructive=False)
def convert_units(value: float, from_unit: str, to_unit: str) -> dict[str, Any]:
    """Convert between units: length m/km/cm/mm/mi/ft/in/yd, mass kg/g/lb/oz, volume l/ml/gal, time s/min/h/day, temperature c/f/k."""
    f, t = from_unit.strip().lower(), to_unit.strip().lower()
    if f in _TEMPS and t in _TEMPS:
        k = {"c": value + 273.15, "f": (value - 32) * 5 / 9 + 273.15, "k": value}[f]
        if k < 0:
            raise ValueError("temperature below absolute zero")
        out = {"c": k - 273.15, "f": (k - 273.15) * 9 / 5 + 32, "k": k}[t]
    else:
        if f not in _UNITS or t not in _UNITS:
            raise ValueError(f"unknown unit: {from_unit if f not in _UNITS else to_unit!r}; known: {sorted(_UNITS) + sorted(_TEMPS)}")
        if _UNITS[f][0] != _UNITS[t][0]:
            raise ValueError(f"cannot convert {_UNITS[f][0]} to {_UNITS[t][0]}")
        out = value * _UNITS[f][1] / _UNITS[t][1]
    return {"value": value, "from_unit": f, "to_unit": t, "result": round(out, 6)}


@register(mcp, NAME, destructive=False)
def date_add(start: str, days: int) -> dict[str, Any]:
    """Add (or subtract, if negative) calendar days to an ISO date."""
    if abs(days) > 100_000:
        raise ValueError("days out of range")
    return {"start": start, "days": days, "result": (_parse_date(start, "start") + timedelta(days=days)).isoformat()}


@register(mcp, NAME, destructive=False)
def date_diff(start: str, end: str) -> dict[str, Any]:
    """Number of CALENDAR days from start to end (end - start)."""
    return {"start": start, "end": end, "days": (_parse_date(end, "end") - _parse_date(start, "start")).days}


@register(mcp, NAME, destructive=False)
def business_days_between(start: str, end: str) -> dict[str, Any]:
    """Number of BUSINESS days (Mon-Fri) in [start, end), excluding start's weekend days; no holidays."""
    s, e = _parse_date(start, "start"), _parse_date(end, "end")
    if e < s:
        raise ValueError("end must not be before start")
    if (e - s).days > 36_600:
        raise ValueError("range too large")
    n = sum(1 for i in range((e - s).days) if (s + timedelta(days=i)).weekday() < 5)
    return {"start": start, "end": end, "business_days": n}


@register(mcp, NAME, destructive=False)
def eval_python(expression: str) -> dict[str, Any]:
    """Evaluate a restricted Python EXPRESSION (no imports, no attributes, no statements), e.g. 'sorted([3,1,2])[0]'."""
    return {"expression": expression, "result": safe_eval(expression, numeric_only=False)}


if __name__ == "__main__":
    mcp.run()
