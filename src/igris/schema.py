"""
Small strict schema validator (replaces pydantic so the project has no heavy dependencies).
- unknown fields are REJECTED (extra="forbid")
- bool is never accepted as a number; numeric strings are never accepted as numbers
- the same schema produces the JSON Schema sent to the language model
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Optional

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class ValidationError(ValueError):
    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True)
class Field:
    kind: str                          # str | int | num | bool | enum | list
    description: str = ""
    required: bool = True
    default: Any = None
    min: Optional[float] = None
    max: Optional[float] = None
    max_len: int = 2000
    pattern: Optional[str] = None
    choices: tuple = ()
    item: Optional["Field"] = None
    max_items: int = 50
    argkind: str = "none"              # policy hint: path | path_new | app | url | process | none

    def json_schema(self) -> dict:
        t = {"str": "string", "int": "integer", "num": "number", "bool": "boolean",
             "enum": "string", "list": "array"}[self.kind]
        out: dict = {"type": t}
        if self.description:
            out["description"] = self.description
        if self.kind == "enum":
            out["enum"] = list(self.choices)
        if self.kind in ("int", "num"):
            if self.min is not None:
                out["minimum"] = self.min
            if self.max is not None:
                out["maximum"] = self.max
        if self.kind == "str" and self.max_len:
            out["maxLength"] = self.max_len
        if self.kind == "list" and self.item is not None:
            out["items"] = self.item.json_schema()
        return out


def Str(description="", *, required=True, default=None, max_len=2000, pattern=None, argkind="none") -> Field:
    return Field("str", description, required, default, max_len=max_len, pattern=pattern, argkind=argkind)


def Int(description="", *, required=True, default=None, min=None, max=None) -> Field:
    return Field("int", description, required, default, min=min, max=max)


def Num(description="", *, required=True, default=None, min=None, max=None) -> Field:
    return Field("num", description, required, default, min=min, max=max)


def Bool(description="", *, required=True, default=None) -> Field:
    return Field("bool", description, required, default)


def Enum(choices, description="", *, required=True, default=None) -> Field:
    return Field("enum", description, required, default, choices=tuple(choices))


def ListOf(item: Field, description="", *, required=True, default=None, max_items=50) -> Field:
    return Field("list", description, required, default, item=item, max_items=max_items)


def _check(name: str, f: Field, v: Any, problems: list):
    if f.kind == "str":
        if not isinstance(v, str):
            problems.append(f"{name}: expected string")
            return None
        if _CTRL.search(v):
            problems.append(f"{name}: contains control characters")
            return None
        if len(v) > f.max_len:
            problems.append(f"{name}: longer than {f.max_len} characters")
            return None
        if f.pattern and not re.fullmatch(f.pattern, v):
            problems.append(f"{name}: does not match the required format")
            return None
        return v
    if f.kind in ("int", "num"):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            problems.append(f"{name}: expected a number")
            return None
        if isinstance(v, float) and not math.isfinite(v):
            problems.append(f"{name}: not a finite number")
            return None
        if f.kind == "int":
            if isinstance(v, float):
                if not v.is_integer():
                    problems.append(f"{name}: expected a whole number")
                    return None
                v = int(v)
        if f.min is not None and v < f.min:
            problems.append(f"{name}: must be >= {f.min}")
            return None
        if f.max is not None and v > f.max:
            problems.append(f"{name}: must be <= {f.max}")
            return None
        return v
    if f.kind == "bool":
        if not isinstance(v, bool):
            problems.append(f"{name}: expected true or false")
            return None
        return v
    if f.kind == "enum":
        if v not in f.choices:
            problems.append(f"{name}: must be one of {list(f.choices)}")
            return None
        return v
    if f.kind == "list":
        if not isinstance(v, list):
            problems.append(f"{name}: expected a list")
            return None
        if len(v) > f.max_items:
            problems.append(f"{name}: more than {f.max_items} items")
            return None
        out = []
        for i, x in enumerate(v):
            r = _check(f"{name}[{i}]", f.item, x, problems)
            out.append(r)
        return out
    problems.append(f"{name}: unknown field type")
    return None


class Schema:
    def __init__(self, fields: dict[str, Field] | None = None):
        self.fields: dict[str, Field] = dict(fields or {})

    def validate(self, data: Any) -> dict:
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise ValidationError(["arguments must be an object"])
        problems: list[str] = []
        for k in data:
            if k not in self.fields:
                problems.append(f"{k}: unknown field")
        out: dict = {}
        for name, f in self.fields.items():
            if name not in data or data[name] is None:
                if f.required:
                    problems.append(f"{name}: required")
                elif f.default is not None:
                    out[name] = f.default
                continue
            before = len(problems)
            val = _check(name, f, data[name], problems)
            if len(problems) == before:
                out[name] = val
        if problems:
            raise ValidationError(problems)
        return out

    def json_schema(self) -> dict:
        # additionalProperties is deliberately omitted from the wire schema: some providers reject it.
        # Strictness is enforced by validate() on our side.
        return {
            "type": "object",
            "properties": {n: f.json_schema() for n, f in self.fields.items()},
            "required": [n for n, f in self.fields.items() if f.required],
        }
