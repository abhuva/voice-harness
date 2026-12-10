"""Implement the built-in functions available to Bases expressions."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext
from functools import lru_cache
from html import escape
from html.parser import HTMLParser
import math
import re
from statistics import mean

from .bases_dates import Duration, datetime_for, epoch, format_date, parse_date, parse_duration, relative_date
from .bases_tags import tag_key
from .bases_values import DisplayValue, FileValue, LinkValue, Tags, join_text, stringify, web_url
from .contracts import VoiceError


GLOBAL_ARITY = {
    "date": (1, 1), "duration": (1, 1), "escapeHTML": (1, 1), "file": (1, 1), "html": (1, 1),
    "icon": (1, 1), "image": (1, 1), "if": (2, 3), "link": (1, 2), "list": (1, 1),
    "max": (1, 64), "min": (1, 64), "now": (0, 0), "number": (1, 1), "today": (0, 0), "random": (0, 0),
}
METHOD_ARITY = {
    "abs": (0, 0), "asFile": (0, 0), "asLink": (0, 1), "ceil": (0, 0), "contains": (1, 1),
    "containsAll": (1, 64), "containsAny": (1, 64), "date": (0, 0), "endsWith": (1, 1),
    "filter": (1, 1), "flat": (0, 0), "floor": (0, 0), "format": (1, 1), "hasLink": (1, 1),
    "hasProperty": (1, 1), "hasTag": (1, 64), "inFolder": (1, 1), "isEmpty": (0, 0),
    "isTruthy": (0, 0), "isType": (1, 1), "join": (1, 1), "keys": (0, 0), "linksTo": (1, 1),
    "lower": (0, 0), "map": (1, 1), "matches": (1, 1), "mean": (0, 0), "reduce": (2, 2), "relative": (0, 0),
    "repeat": (1, 1), "replace": (2, 2), "reverse": (0, 0), "round": (0, 1), "slice": (1, 2),
    "sort": (0, 0), "split": (1, 2), "startsWith": (1, 1), "time": (0, 0), "title": (0, 0),
    "toFixed": (1, 1), "toString": (0, 0), "trim": (0, 0), "unique": (0, 0), "values": (0, 0),
}
_LIMIT = 64 * 1024
_TAGS = frozenset({"a", "abbr", "b", "blockquote", "br", "code", "del", "div", "em", "i", "kbd",
                   "li", "mark", "ol", "p", "pre", "s", "small", "span", "strong", "sub", "sup", "u", "ul"})
_DISCARD = frozenset({"script", "style", "iframe", "object", "embed", "svg", "math", "template"})


class _Markup(HTMLParser):
    """Translate presentation HTML to a small, inert tree of allowed nodes."""

    def __init__(self):
        super().__init__()
        self.root = []
        self.stack = [("", self.root)]
        self.discard = []

    def handle_starttag(self, tag, attrs):
        if self.discard:
            if tag in _DISCARD and tag != "embed":
                self.discard.append(tag)
            return
        if tag in _DISCARD:
            if tag != "embed":
                self.discard.append(tag)
            return
        if tag not in _TAGS or len(self.stack) >= 32:
            return
        node = {"tag": tag, "children": []}
        if tag == "a" and (url := web_url(dict(attrs).get("href") or "")):
            node["href"] = url
        self.stack[-1][1].append(node)
        if tag != "br":
            self.stack.append((tag, node["children"]))

    def handle_endtag(self, tag):
        if self.discard:
            if self.discard[-1] == tag:
                self.discard.pop()
            return
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        if not self.discard:
            self.stack[-1][1].append(data)


def markup(text):
    parser = _Markup()
    parser.feed(text[:_LIMIT])
    parser.close()
    return DisplayValue("html", parser.root)


@lru_cache(maxsize=128)
def compile_regex(pattern, flags):
    if len(set(flags)) != len(flags) or set(flags) - set("dgimsuvy") or "u" in flags and "v" in flags:
        raise VoiceError("Use valid, distinct JavaScript regular expression flags in Bases.")
    try:
        import regex
    except ImportError:
        raise VoiceError("Install the Bases regex dependency to use regular expressions.") from None
    options = regex.VERSION1 if "v" in flags else regex.VERSION0
    for flag, option in (("i", regex.I), ("m", regex.M), ("s", regex.S)):
        if flag in flags:
            options |= option
    # JavaScript's named backreference syntax differs from the Python API.
    pattern = re.sub(r"(?<!\\)\\k<(\w+)>", r"\\g<\1>", pattern)
    if not ({"u", "v"} & set(flags)):
        options |= regex.ASCII
    try:
        return regex.compile(pattern, options)
    except regex.error:
        raise VoiceError("Use a valid regular expression in Bases.") from None


@dataclass(frozen=True)
class RegexValue:
    pattern: str
    flags: str

    def __str__(self):
        return f"/{self.pattern}/{self.flags}"

    def matches(self, text):
        compiled = compile_regex(self.pattern, self.flags)
        search = compiled.match if "y" in self.flags else compiled.search
        return search(text, timeout=.03) is not None

    def replacement_matches(self, text):
        compiled = compile_regex(self.pattern, self.flags)
        expected = 0
        for match in compiled.finditer(text, timeout=.03):
            if "y" in self.flags and match.start() != expected:
                break
            yield match
            if "g" not in self.flags:
                break
            expected = match.end() + (match.start() == match.end())

    def split(self, text, limit, consume):
        compiled = compile_regex(self.pattern, self.flags)
        cursor = 0
        parts = []
        for match in compiled.finditer(text, timeout=.03):
            if match.start() == match.end() and match.start() in (cursor, len(text)):
                continue
            consume(1 + len(match.groups()))
            parts.append(text[cursor:match.start()])
            parts.extend(match.groups())
            if len(parts) >= limit:
                return parts[:limit]
            cursor = match.end()
        if text or not compiled.match(text, timeout=.03):
            parts.append(text[cursor:])
        return parts


def replace_matches(text, matches, replacement, consume):
    def parts():
        cursor = 0
        for match in matches:
            consume()
            yield text[cursor:match.start()]
            yield replacement_text(text, match, replacement)
            cursor = match.end()
        yield text[cursor:]
    return join_text(parts(), "")


def replacement_text(text, match, replacement):
    def expand(token):
        key = token[0][1:]
        if key == "$":
            return "$"
        if key == "&":
            return match[0]
        if key == "\x60":
            return text[:match.start()]
        if key == "'":
            return text[match.end():]
        if key.startswith("<"):
            return (match.groupdict().get(key[1:-1]) or "") if match.groupdict() else token[0]
        index = int(key)
        if 0 < index <= len(match.groups()):
            return match[index] or ""
        if len(key) == 2 and 0 < int(key[0]) <= len(match.groups()):
            return (match[int(key[0])] or "") + key[1]
        return token[0]
    tokens = re.finditer(r"(?P<substitution>\$(?:[$&'\x60]|<[^>]+>|\d{1,2}))|[^$]+|\$", replacement)
    return join_text((expand(token) if token.lastgroup else token[0] for token in tokens), "")


def numeric(value):
    return type(value) in (float, int)


def kind(value):
    if isinstance(value, LinkValue):
        return "url" if value.external else "link"
    if isinstance(value, FileValue):
        return "file"
    if isinstance(value, date):
        return "date"
    if isinstance(value, Duration):
        return "duration"
    if isinstance(value, RegexValue):
        return "regexp"
    if isinstance(value, DisplayValue):
        return value.kind
    if numeric(value):
        return "number"
    if isinstance(value, list):
        return "list"
    return {str: "string", bool: "boolean", dict: "object"}.get(type(value), "null")


def truth(value):
    return bool(value) if value is None or isinstance(value, (str, bool, list, dict)) or numeric(value) else True


def order_key(value):
    if isinstance(value, date):
        return "date", epoch(value)
    if isinstance(value, Duration):
        return "duration", value.total_seconds()
    if numeric(value):
        return "number", value
    if isinstance(value, FileValue):
        return "file", value.path.casefold()
    if isinstance(value, LinkValue):
        return "link", value.key.casefold()
    return kind(value), stringify(value).casefold()


def equal(view, source, left, right):
    if (matched := view.equal(source, left, right)) is not None:
        return matched
    if isinstance(left, date) and isinstance(right, date):
        return epoch(left) == epoch(right)
    if isinstance(left, Duration) and isinstance(right, Duration):
        return left.total_seconds() == right.total_seconds()
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(equal(view, source, a, b) for a, b in zip(left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(equal(view, source, value, right[key]) for key, value in left.items())
    return kind(left) == kind(right) and left == right


def has_tags(tags, values):
    return any(value == tag or tag.startswith(value + "/") for item in values if (value := tag_key(item))
               for tag in tags)


def contains(view, source, value, needle):
    if isinstance(value, Tags):
        return has_tags([key for item in value if (key := tag_key(item))], [needle])
    if isinstance(value, list):
        return any(equal(view, source, item, needle) for item in value)
    if isinstance(value, LinkValue) and value.external:
        value = value.target
    if isinstance(value, str) and isinstance(needle, str):
        return needle in value
    if isinstance(value, LinkValue):
        return equal(view, source, value, needle)
    return False


def to_number(value):
    if numeric(value):
        return value
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, date):
        return epoch(value) * 1000
    if isinstance(value, Duration):
        return value.total_seconds() * 1000
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0
        if re.fullmatch(r"0(?:[xX][0-9a-fA-F]+|[bB][01]+|[oO][0-7]+)", text):
            return int(text, 0)
        if re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", text):
            number = float(text)
            return number if math.isfinite(number) else None
    return None


def global_call(view, source, name, args, now, random_value):
    value = args[0] if args else None
    if name == "link":
        return view.link(source, value, args[1] if len(args) == 2 else None)
    if name == "file":
        return view.as_file(source, value)
    if name == "list":
        return value if isinstance(value, list) else [value]
    if name in ("max", "min"):
        return (max if name == "max" else min)(args) if all(map(numeric, args)) else None
    if name in ("now", "today", "random"):
        return {"now": now, "today": now.replace(hour=0, minute=0, second=0, microsecond=0),
                "random": random_value}[name]
    if name == "image":
        return DisplayValue("image", cover) if (cover := view.cover(source, value)) else None
    if name == "icon":
        return DisplayValue("icon", value) if isinstance(value, str) and re.fullmatch(r"[a-z0-9-]{1,80}", value) else None
    if name == "html":
        return markup(value) if isinstance(value, str) else None
    if name == "escapeHTML":
        return escape(value) if isinstance(value, str) else None
    return {"date": parse_date, "duration": parse_duration, "number": to_number}[name](value)


def file_method(view, value, name, args):
    item = args[0] if args else None
    path = value.path
    if name == "asLink":
        return view.link(path, value, item)
    if name == "hasProperty":
        return isinstance(item, str) and item in view.properties(path)
    if name == "hasTag":
        return has_tags(view.file_field(value, "tags"), args)
    if name == "inFolder":
        folder = item.strip("/") if isinstance(item, str) else None
        actual = view.file_field(value, "folder")
        return folder is not None and (not folder or actual == folder or actual.startswith(folder + "/"))
    if name == "hasLink":
        target = view.link(path, item)
        if target is None or target.external:
            return False
        return any((other.target == target.target if target.target else
                   other.key.split("#", 1)[0] == target.key.split("#", 1)[0]) for other, _ in view.outgoing(path))
    return None


def string_method(text, name, args, consume):
    first = args[0] if args else None
    if name in ("endsWith", "startsWith"):
        return isinstance(first, str) and (text.endswith(first) if name == "endsWith" else text.startswith(first))
    if name == "slice":
        return text[int(args[0]):int(args[1]) if len(args) == 2 else None] if all(map(numeric, args)) else None
    if name == "split":
        if len(args) == 2 and not numeric(args[1]):
            return None
        limit = int(args[1]) % (2**32) if len(args) == 2 else 2**32 - 1
        if not limit:
            return []
        if isinstance(first, RegexValue):
            return first.split(text, limit, consume)
        if isinstance(first, str):
            return text.split(first, limit)[:limit] if first else list(text[:limit])
    if name == "repeat" and numeric(first):
        count = int(first)
        if count < 0:
            return None
        if len(text) * count > _LIMIT:
            raise VoiceError("This Bases formula produced too much text.")
        return text * count if text else ""
    if name == "replace" and isinstance(args[1], str):
        if isinstance(first, RegexValue):
            return replace_matches(text, first.replacement_matches(text), args[1], consume)
        if isinstance(first, str):
            return replace_matches(text, re.finditer(re.escape(first), text), args[1], consume)
    transform = {"lower": str.lower, "title": str.title, "trim": str.strip}.get(name)
    if transform:
        return transform(text)
    return text[::-1] if name == "reverse" else None


def number_method(value, name, args):
    if name in ("abs", "ceil", "floor"):
        return {"abs": abs, "ceil": math.ceil, "floor": math.floor}[name](value)
    digits = int(args[0]) if args and numeric(args[0]) else 0
    if args and not numeric(args[0]):
        return None
    if not -100 <= digits <= 100:
        return None
    if name == "round":
        factor = 10.0 ** digits
        return math.floor(value * factor + .5) / factor
    if name == "toFixed" and digits >= 0:
        if abs(value) >= 1e21:
            return repr(float(value))
        with localcontext() as context:
            context.prec = 130
            number = Decimal.from_float(float(value)).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
            return f"{number:.{digits}f}"
    return None


def method(view, source, value, name, args, now, consume):
    first = args[0] if args else None
    if name == "isTruthy":
        return truth(value)
    if name == "isType":
        return kind(value) == first
    if name == "toString":
        return stringify(value)
    if name == "isEmpty":
        return value is None or isinstance(value, (list, dict, str)) and not value
    if name in ("containsAll", "containsAny"):
        combine = all if name == "containsAll" else any
        return combine(contains(view, source, value, needle) for needle in args)
    if name == "contains":
        return contains(view, source, value, first)
    if isinstance(value, FileValue):
        return file_method(view, value, name, args)
    if isinstance(value, LinkValue):
        if name == "asFile":
            return view.as_file(source, value)
        if name == "linksTo":
            file = view.as_file(source, value)
            target = view.as_file(source, first)
            return file_method(view, file, "hasLink", [target]) if file and target else False
        if not value.external:
            return None
        value = value.target
    if isinstance(value, str):
        return string_method(value, name, args, consume)
    if numeric(value):
        return number_method(value, name, args)
    if isinstance(value, date):
        if name == "format":
            return format_date(value, first) if isinstance(first, str) else None
        if name == "date":
            stamp = datetime_for(value)
            return stamp.replace(hour=0, minute=0, second=0, microsecond=0)
        if name == "time":
            return format_date(value, "HH:mm:ss")
        return relative_date(value, now) if name == "relative" else None
    if isinstance(value, RegexValue) and name == "matches" and isinstance(first, str):
        consume()
        return value.matches(first)
    if isinstance(value, dict) and name in ("keys", "values"):
        return list(value.keys() if name == "keys" else value.values())
    if not isinstance(value, list):
        return None
    if name == "mean":
        consume(len(value))
        numbers = [item for item in value if numeric(item)]
        return mean(numbers) if numbers else None
    if name == "join":
        return join_text(map(stringify, value), first) if isinstance(first, str) else None
    if name == "reverse":
        return value[::-1]
    if name == "slice":
        return value[int(first):int(args[1]) if len(args) == 2 else None] if all(map(numeric, args)) else None
    if name == "flat":
        consume(sum(len(child) if isinstance(child, list) else 1 for child in value))
        return [item for child in value for item in (child if isinstance(child, list) else [child])]
    if name == "sort":
        return sorted(value, key=order_key)
    if name == "unique":
        result = []
        for item in value:
            consume(len(result) + 1)
            if not any(equal(view, source, item, seen) for seen in result):
                result.append(item)
        return result
    return None
