"""Strict reading of the XML inputs (private to the parsers).

Every accessor raises :class:`InputError` naming the file, the element (its
tag and its identifying attribute) and the attribute, so that an input error
is reported where it is, not where the parser noticed it.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Final

from .errors import InputError

_MISSING: Final = object()
_IDENTIFYING = ("name", "model", "app_name", "task_type", "actor", "channel", "level")


def describe(el: ET.Element) -> str:
    """``<tag name='x'>``: the element as a person finds it in the file."""
    for key in _IDENTIFYING:
        if key in el.attrib:
            return f"<{el.tag} {key}={el.attrib[key]!r}>"
    return f"<{el.tag}>"


class Reader:
    """An XML file with checked access to its elements and attributes."""

    def __init__(self, path: str, *roots: str):
        self.path = str(path)
        try:
            tree = ET.parse(self.path)
        except FileNotFoundError:
            raise InputError("file not found", path=self.path) from None
        except ET.ParseError as e:
            raise InputError(f"not well-formed XML ({e})", path=self.path) from None
        except OSError as e:
            raise InputError(f"cannot be read ({e.strerror or e})", path=self.path) from None
        self.root = tree.getroot()
        if roots and self.root.tag not in roots:
            expected = " or ".join(f"<{r}>" for r in roots)
            raise InputError(f"the root element is <{self.root.tag}>, expected {expected}",
                             path=self.path)

    def error(self, el: ET.Element, message: str) -> InputError:
        return InputError(message, path=self.path, where=describe(el))

    def only(self, el: ET.Element, *attrs: str) -> None:
        """Reject an attribute that is not one of ``attrs``. For elements whose
        optional attributes switch something on: a misspelt one would leave
        the default in force without a word."""
        for attr in el.attrib:
            if attr not in attrs:
                raise self.error(el, f"unknown attribute {attr!r}; the attributes are "
                                     f"{list(attrs)}")

    def text(self, el: ET.Element, attr: str, default: object = _MISSING) -> str:
        if attr in el.attrib:
            return el.attrib[attr]
        if default is _MISSING:
            raise self.error(el, f"missing attribute {attr!r}")
        return default  # type: ignore[return-value]

    def integer(self, el: ET.Element, attr: str, default: object = _MISSING,
                minimum: int | None = None, maximum: int | None = None) -> int:
        if attr not in el.attrib:
            if default is _MISSING:
                raise self.error(el, f"missing attribute {attr!r}")
            return default  # type: ignore[return-value]
        raw = el.attrib[attr]
        try:
            value = int(raw)
        except ValueError:
            try:
                as_float = float(raw)
            except ValueError:
                raise self.error(el, f"attribute {attr}={raw!r} is not a number") from None
            if not as_float.is_integer():
                raise self.error(el, f"attribute {attr}={raw!r} must be a whole number")
            value = int(as_float)
        self._range(el, attr, raw, value, minimum, maximum)
        return value

    def number(self, el: ET.Element, attr: str, default: object = _MISSING,
               minimum: float | None = None, maximum: float | None = None) -> float:
        if attr not in el.attrib:
            if default is _MISSING:
                raise self.error(el, f"missing attribute {attr!r}")
            return default  # type: ignore[return-value]
        raw = el.attrib[attr]
        try:
            value = float(raw)
        except ValueError:
            raise self.error(el, f"attribute {attr}={raw!r} is not a number") from None
        if value != value or value in (float("inf"), float("-inf")):
            raise self.error(el, f"attribute {attr}={raw!r} is not a finite number")
        self._range(el, attr, raw, value, minimum, maximum)
        return value

    def boolean(self, el: ET.Element, attr: str, default: bool) -> bool:
        if attr not in el.attrib:
            return default
        raw = el.attrib[attr].strip().lower()
        if raw not in ("true", "false"):
            raise self.error(el, f"attribute {attr}={el.attrib[attr]!r} must be 'true' or 'false'")
        return raw == "true"

    def _range(self, el, attr, raw, value, minimum, maximum) -> None:
        if minimum is not None and value < minimum:
            raise self.error(el, f"attribute {attr}={raw!r} must be at least {minimum}")
        if maximum is not None and value > maximum:
            raise self.error(el, f"attribute {attr}={raw!r} must be at most {maximum}")
