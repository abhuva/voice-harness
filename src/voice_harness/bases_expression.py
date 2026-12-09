"""Parse the expression language shared by Bases filters and formulas."""

import json
import math
import re

from .contracts import VoiceError


_TOKEN = re.compile(r"""(?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')|"""
                    r"""(?P<number>(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)|"""
                    r"""(?P<name>[^\W\d]\w*|\$[_\w]*)|"""
                    r"""(?P<op>==|!=|<=|>=|&&|\|\||[()\[\].,+*/%<>!\-])""")
_REGEX = re.compile(r"/((?:\\.|\[(?:\\.|[^\]\\\r\n])*\]|[^/\\\[\r\n])*)/([A-Za-z]*)")
_PRECEDENCE = {op: priority for priority, ops in enumerate(
    ("||", "&&", "== !=", "< <= > >=", "+ -", "* / %"), 1) for op in ops.split()}
NAMESPACES = ("note", "file", "formula")


def _literal(token):
    if token.startswith("'"):
        value = re.sub(r'\\.|"', lambda match: {
            "\\'": "'", '"': '\\"'}.get(match[0], match[0]), token[1:-1])
        token = '"' + value + '"'
    value = json.loads("0" + token if token.startswith(".") else token)
    if isinstance(value, str):
        value.encode("utf-8")
    elif type(value) is float and not math.isfinite(value):
        raise ValueError("Non-finite Bases number")
    return value


class Expression:
    def __init__(self, source):
        self.source = source
        self.position = 0
        self.token = self.next_token()

    def next_token(self):
        source = self.source
        while self.position < len(source) and source[self.position].isspace():
            self.position += 1
        if self.position == len(source):
            return "", ""
        match = _TOKEN.match(source, self.position)
        if not match:
            raise VoiceError(f"Unexpected Bases expression syntax at character {self.position + 1}.")
        self.position = match.end()
        return match.lastgroup, match[0]

    def take(self):
        token = self.token
        self.token = self.next_token()
        return token

    def accept(self, value):
        if self.token[1] != value:
            return False
        self.take()
        return True

    def require(self, value):
        if not self.accept(value):
            raise VoiceError(f"Expected {value!r} in the Bases expression.")

    def sequence(self, end):
        items = []
        if not self.accept(end):
            while True:
                items.append(self.read())
                if self.accept(end):
                    break
                self.require(",")
                if self.accept(end):
                    break
        return tuple(items)

    def atom(self):
        category, value = self.token
        if value == "/":
            match = _REGEX.match(self.source, self.position - 1)
            if not match:
                raise VoiceError("Use a complete regular expression literal in Bases.")
            self.position = match.end()
            self.token = self.next_token()
            return ("regex", *match.groups())
        self.take()
        if value == "(":
            node = self.read()
            self.require(")")
            return node
        if value == "[":
            return ("array", self.sequence("]"))
        if category in ("string", "number") or value in ("true", "false", "null"):
            return ("value", _literal(value))
        if category == "name":
            return ("call", value, self.sequence(")")) if self.accept("(") else ("name", value)
        raise VoiceError("Expected a value in the Bases expression.")

    def primary(self):
        if self.token[1] in ("!", "-"):
            return ("unary", self.take()[1], self.primary())
        node = self.atom()
        while self.token[1] in (".", "["):
            if self.accept("."):
                category, member = self.take()
                if category != "name":
                    raise VoiceError("Choose a property or method after the dot.")
                if self.accept("("):
                    node = ("method", node, member, self.sequence(")"))
                    continue
                field = ("value", member)
            else:
                self.require("[")
                field = self.read()
                self.require("]")
            if node[0] == "name" and node[1] in NAMESPACES and field[0] == "value" and isinstance(field[1], str):
                node = ("property", node[1], field[1])
            else:
                node = ("member", node, field)
        return node

    def read(self, minimum=1):
        value = self.primary()
        while _PRECEDENCE.get(self.token[1], 0) >= minimum:
            symbol = self.take()[1]
            value = ("binary", symbol, value, self.read(_PRECEDENCE[symbol] + 1))
        return value


def expression(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 2048:
        raise VoiceError("Use a nonempty Bases expression of at most 2,048 characters.")
    try:
        parser = Expression(value.strip())
        result = parser.read()
        if parser.token[1]:
            raise VoiceError("Unexpected text after the Bases expression.")
        return result
    except UnicodeError:
        raise VoiceError("Use valid Unicode text in the Bases expression.") from None
    except (ValueError, RecursionError):
        raise VoiceError("Invalid literal or nesting in the Bases expression.") from None


def property_reference(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 2048:
        raise VoiceError("Choose a note, file or formula property.")
    if value.startswith("note["):
        node = expression(value)
        if node[:2] != ("property", "note"):
            raise VoiceError("Choose a note property.")
        return node
    namespace, dot, name = value.partition(".")
    if dot and namespace in NAMESPACES and name:
        return "property", namespace, name
    return "property", "note", value
