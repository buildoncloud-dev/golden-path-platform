"""miniyaml - a deliberately small, dependency-free YAML reader.

The golden path tooling must run on a laptop, in a container, and in CI with
`python` and nothing else - no PyYAML, no virtualenv, no network. This module
implements exactly the YAML subset this repository writes and reads:

  * block mappings and block sequences, nested by indentation
  * one level of flow collections: [a, b] and {a: b}
  * single/double quoted scalars and plain scalars
  * literal/folded block scalars: |, |-, >, >-

Plain scalars are type-converted (bool / int / float / null); everything else
is returned as a string, so callers compare with str() or parse explicitly.

Deliberately unsupported (raise YamlError instead of silently misreading a
file): anchors, aliases, tags, multi-document streams, merge keys, complex
keys, tabs as indentation, blank lines inside block scalars.
"""

from __future__ import annotations

import re

__all__ = ["YamlError", "load", "load_file"]

_INT = re.compile(r"^-?\d+$")
_FLOAT = re.compile(r"^-?\d+\.\d+$")
_TRUE = {"true", "True", "TRUE", "yes", "on"}
_FALSE = {"false", "False", "FALSE", "no", "off"}
_NULL = {"", "~", "null", "Null", "NULL"}


class YamlError(ValueError):
    """Input is malformed, or uses YAML this reader does not implement."""


class _Line:
    __slots__ = ("indent", "text", "raw", "no")

    def __init__(self, indent: int, text: str, raw: str, no: int) -> None:
        self.indent = indent
        self.text = text
        self.raw = raw
        self.no = no


# --------------------------------------------------------------------------- #
# public API
# --------------------------------------------------------------------------- #
def load_file(path) -> object:
    with open(path, "r", encoding="utf-8") as fh:
        return load(fh.read(), source=str(path))


def load(text: str, source: str = "<string>") -> object:
    lines = _lex(text, source)
    if not lines:
        return {}
    value, index = _parse_block(lines, 0, lines[0].indent, source)
    if index != len(lines):
        raise YamlError(
            f"{source}:{lines[index].no}: unexpected indentation "
            f"(got {lines[index].indent}, expected end of document)"
        )
    return value


# --------------------------------------------------------------------------- #
# lexing: strip comments, drop blank lines, record indentation
# --------------------------------------------------------------------------- #
def _strip_comment(line: str) -> str:
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def _lex(text: str, source: str) -> list[_Line]:
    lines: list[_Line] = []
    for no, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.lstrip(" ")
        if stripped.startswith("\t"):
            raise YamlError(f"{source}:{no}: tabs are not allowed for indentation")
        body = _strip_comment(raw).rstrip()
        if not body.strip():
            continue
        indent = len(body) - len(body.lstrip(" "))
        lines.append(_Line(indent, body.strip(), raw, no))
    return lines


# --------------------------------------------------------------------------- #
# block structure
# --------------------------------------------------------------------------- #
def _is_seq_item(line: _Line) -> bool:
    return line.text.startswith("-") and (len(line.text) == 1 or line.text[1] == " ")


def _parse_block(lines: list[_Line], i: int, indent: int, source: str):
    if _is_seq_item(lines[i]):
        return _parse_seq(lines, i, indent, source)
    return _parse_map(lines, i, indent, source)


def _parse_map(lines: list[_Line], i: int, indent: int, source: str, seed=None):
    out = dict(seed or {})
    while i < len(lines) and lines[i].indent == indent:
        line = lines[i]
        if _is_seq_item(line):
            raise YamlError(f"{source}:{line.no}: sequence item inside a mapping")
        key, rest = _split_kv(line.text)
        if key is None:
            raise YamlError(f"{source}:{line.no}: expected 'key: value', got {line.text!r}")
        i += 1
        out[key], i = _resolve_value(rest, lines, i, indent, source)
    return out, i


def _parse_seq(lines: list[_Line], i: int, indent: int, source: str):
    out = []
    while i < len(lines) and lines[i].indent == indent and _is_seq_item(lines[i]):
        line = lines[i]
        rest = line.text[1:].strip()
        i += 1
        if not rest:
            if i < len(lines) and lines[i].indent > indent:
                value, i = _parse_block(lines, i, lines[i].indent, source)
            else:
                value = ""
            out.append(value)
            continue

        key, value_text = _split_kv(rest)
        if key is None:
            if i < len(lines) and lines[i].indent > indent:
                raise YamlError(
                    f"{source}:{lines[i].no}: nested block under a scalar list item "
                    "is not supported"
                )
            out.append(_parse_flow(rest, source) if rest[0] in "[{" else _scalar(rest))
            continue

        # "- key: value" opens a mapping item; following keys line up with `key`.
        key_indent = line.indent + (len(line.text) - len(rest))
        first_value, i = _resolve_value(value_text, lines, i, key_indent, source)
        item, i = _parse_map(lines, i, key_indent, source, seed={key: first_value})
        out.append(item)
    return out, i


def _resolve_value(rest: str, lines: list[_Line], i: int, parent_indent: int, source: str):
    if rest in ("|", "|-", "|+", ">", ">-", ">+"):
        return _block_scalar(lines, i, parent_indent, rest.startswith(">"))
    if rest == "":
        if i < len(lines) and lines[i].indent > parent_indent:
            return _parse_block(lines, i, lines[i].indent, source)
        return "", i
    if rest[0] in "[{":
        return _parse_flow(rest, source), i
    return _scalar(rest), i


def _block_scalar(lines: list[_Line], i: int, parent_indent: int, folded: bool):
    body: list[str] = []
    while i < len(lines) and lines[i].indent > parent_indent:
        body.append(lines[i].raw)
        i += 1
    if not body:
        return "", i
    cut = min(len(raw) - len(raw.lstrip(" ")) for raw in body)
    parts = [raw[cut:] for raw in body]
    return (" " if folded else "\n").join(parts), i


# --------------------------------------------------------------------------- #
# scalars and flow collections
# --------------------------------------------------------------------------- #
def _split_kv(text: str):
    """Split 'key: value' at the first top-level colon. Returns (key, rest)."""
    quote = ""
    depth = 0
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == ":" and depth == 0:
            rest = text[i + 1:]
            if rest == "" or rest[0] in " \t":
                return text[:i].strip(), rest.strip()
    return None, None


def _parse_flow(text: str, source: str = "<flow>"):
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_flow_item(part, source) for part in _split_flow(inner)]
    if text.startswith("{") and text.endswith("}"):
        inner = text[1:-1].strip()
        if not inner:
            return {}
        out = {}
        for part in _split_flow(inner):
            key, value = _split_kv(part)
            if key is None:
                raise YamlError(f"{source}: malformed flow mapping: {part!r}")
            out[key] = _flow_item(value or "", source)
        return out
    raise YamlError(f"{source}: malformed flow collection: {text!r}")


def _flow_item(text: str, source: str):
    text = text.strip()
    if text[:1] in ("[", "{"):
        return _parse_flow(text, source)
    return _scalar(text)


def _split_flow(text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    quote = ""
    depth = 0
    for ch in text:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch in "[{":
            depth += 1
            buf.append(ch)
        elif ch in "]}":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _scalar(text: str):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        inner = text[1:-1]
        if text[0] == '"':
            return inner.replace("\\n", "\n").replace('\\"', '"')
        return inner.replace("''", "'")
    if text in _NULL:
        return None
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    if _INT.match(text):
        return int(text)
    if _FLOAT.match(text):
        return float(text)
    return text
