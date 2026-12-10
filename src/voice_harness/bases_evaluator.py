"""Polymorphic evaluation of parsed Bases expressions over one index snapshot."""

from datetime import date
from hashlib import blake2b
import math
import operator
from time import monotonic

from .bases_dates import Duration, epoch, offset, parse_duration
from .bases_expression import expression
from .bases_functions import (GLOBAL_ARITY, METHOD_ARITY, RegexValue, compile_regex, equal,
                              global_call, method, numeric, order_key, truth)
from .bases_values import FILE_FIELDS, FileValue, LinkValue, stringify
from .contracts import VoiceError


_COMPARISONS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
_MATH = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv, "%": math.fmod}
_LOOPS = ("map", "filter", "reduce")
_DATE_FIELDS = {"year", "month", "day", "hour", "minute", "second", "millisecond"}


class FormulaLanguage:
    """Validate reachable formulas once, sharing their trees across result rows."""

    def __init__(self, formulas):
        self.formulas = formulas
        self.parsed = {}
        self.visiting = set()
        self.uses_tags = False
        self.uses_backlinks = False
        self.uses_links = False
        self.random_sites = {}

    def validate(self, node):
        kind, *args = node
        if kind == "property":
            namespace, name = args
            if namespace == "formula":
                self.formula(name)
            elif namespace == "file":
                self.file_property(name)
        elif kind in ("method", "call"):
            if kind == "method":
                target, name, arguments = args
                methods = METHOD_ARITY
                if name.casefold() == "aslink":
                    name = "asLink"
                if name == "hasTag":
                    self.uses_tags = True
                if name in ("hasLink", "linksTo"):
                    self.uses_links = True
                self.validate(target)
            else:
                name, arguments = args
                methods = GLOBAL_ARITY
                if name == "random":
                    self.random_sites.setdefault(id(node), len(self.random_sites))
            limits = methods.get(name)
            if not limits or not limits[0] <= len(arguments) <= limits[1]:
                raise VoiceError(f"Unsupported Bases function {name}() or argument count.")
            for argument in arguments:
                self.validate(argument)
        elif kind == "regex":
            compile_regex(*args)
        elif kind in ("member", "binary", "unary", "array"):
            if kind == "member" and args[1][0] == "value" and isinstance(args[1][1], str):
                name = args[1][1]
                self.uses_tags |= name == "tags"
                self.uses_links |= name in ("links", "embeds")
                self.uses_backlinks |= name == "backlinks"
            for child in args[1:] if kind in ("binary", "unary") else args[0] if kind == "array" else args:
                self.validate(child)

    def file_property(self, name):
        if name not in FILE_FIELDS:
            raise VoiceError(f"Unsupported property file.{name}.")
        self.uses_tags |= name == "tags"
        self.uses_links |= name in ("links", "embeds")
        self.uses_backlinks |= name == "backlinks"

    def formula(self, name):
        if name in self.visiting:
            raise VoiceError(f"Circular formula reference at {name!r}.")
        if name not in self.formulas:
            raise VoiceError(f"Unsupported property formula.{name}.")
        if name not in self.parsed:
            self.visiting.add(name)
            try:
                node = expression(self.formulas[name])
                self.validate(node)
                self.parsed[name] = node
            finally:
                self.visiting.remove(name)
        return self.parsed[name]


class Evaluation:
    def __init__(self, language, view, source, context, now, seed, deadline):
        self.language = language
        self.view = view
        self.file = FileValue(source)
        self.this = FileValue(context)
        self.now = now
        self.seed = seed
        self.deadline = deadline
        if monotonic() > self.deadline:
            raise VoiceError("This Base query took too long. Narrow the view to a folder or simpler filters.")
        self.budget = 40_000
        self.memo = {}
        self.active = set()

    def consume(self, count=1):
        self.budget -= count
        if self.budget < 0:
            raise VoiceError("This Bases formula does too much work for one row.")
        if self.budget % 128 < count and monotonic() > self.deadline:
            raise VoiceError("This Base query took too long. Narrow the view to a folder or simpler filters.")

    def property(self, namespace, name):
        if namespace == "file":
            return self.view.file_field(self.file, name)
        if namespace == "note":
            return self.view.properties(self.file.path).get(name)
        if name not in self.memo:
            if name in self.active:
                raise VoiceError(f"Circular formula reference at {name!r}.")
            self.active.add(name)
            try:
                self.memo[name] = self.value(self.language.formula(name), {})
            finally:
                self.active.remove(name)
        return self.memo[name]

    def member(self, target, key):
        if isinstance(target, FileValue) and isinstance(key, str):
            return self.view.file_field(target, key)
        if isinstance(target, _Context):
            if key == "file":
                return target.file
            properties = self.view.properties(target.file.path)
            return properties if key == "note" else properties.get(key) if isinstance(key, str) else None
        if isinstance(target, _Formulas):
            return self.property("formula", key) if isinstance(key, str) else None
        if isinstance(target, dict):
            return target.get(stringify(key))
        if isinstance(target, date) and isinstance(key, str) and key in _DATE_FIELDS:
            return getattr(target, key, 0) if key != "millisecond" else getattr(target, "microsecond", 0) // 1000
        if isinstance(target, LinkValue) and target.external:
            target = target.target
        if isinstance(target, (str, list)):
            if key == "length":
                return len(target)
            if numeric(key) and int(key) == key and 0 <= key < len(target):
                return target[int(key)]
        return None

    def value(self, node, scope):
        self.consume()
        result = self.evaluate(node, scope)
        if isinstance(result, str):
            self.consume(len(result) // 256)
        return result

    def evaluate(self, node, scope):
        kind, *parts = node
        if kind == "value":
            return parts[0]
        if kind == "regex":
            return RegexValue(*parts)
        if kind == "array":
            return [self.value(child, scope) for child in parts[0]]
        if kind == "name":
            name = parts[0]
            if name in scope:
                return scope[name]
            if name == "note":
                return self.view.properties(self.file.path)
            if name == "file":
                return self.file
            if name == "formula":
                return _Formulas()
            if name == "this":
                return _Context(self.this)
            return self.property("note", name)
        if kind == "property":
            return self.property(*parts)
        if kind == "member":
            return self.member(self.value(parts[0], scope), self.value(parts[1], scope))
        if kind == "unary":
            symbol, child = parts
            value = self.value(child, scope)
            if symbol == "!":
                return not truth(value)
            return -value if numeric(value) else value.scale(-1) if isinstance(value, Duration) else None
        if kind == "binary":
            symbol, left, right = parts
            left = self.value(left, scope)
            if symbol == "&&":
                return truth(left) and truth(self.value(right, scope))
            if symbol == "||":
                return truth(left) or truth(self.value(right, scope))
            return self.binary(symbol, left, self.value(right, scope))
        if kind == "call":
            name, args = parts
            if name == "if":
                if truth(self.value(args[0], scope)):
                    return self.value(args[1], scope)
                return self.value(args[2], scope) if len(args) == 3 else None
            random_value = 0
            if name == "random":
                site = self.language.random_sites[id(node)]
                digest = blake2b(f"{self.seed}:{self.file.path}:{site}".encode(), digest_size=8).digest()
                random_value = (int.from_bytes(digest) >> 11) / 2**53
            return global_call(self.view, self.file.path, name, self.arguments(args, scope),
                               self.now, random_value)
        target, name, args = parts
        result = self.value(target, scope)
        if name in _LOOPS:
            return self.iterate(result, name, args, scope)
        return method(self.view, self.file.path, result, "asLink" if name.casefold() == "aslink" else name,
                      self.arguments(args, scope), self.now, self.consume)

    def arguments(self, nodes, scope):
        return [value.file if isinstance(value, _Context) else value
                for value in (self.value(node, scope) for node in nodes)]

    def iterate(self, items, name, args, scope):
        if not isinstance(items, list):
            return None
        local = scope.copy()
        if name == "reduce":
            acc = self.value(args[1], scope)
            for index, item in enumerate(items):
                local.update(value=item, index=index, acc=acc)
                acc = self.value(args[0], local)
            return acc
        results = []
        for index, item in enumerate(items):
            local.update(value=item, index=index)
            value = self.value(args[0], local)
            if name == "map":
                results.append(value)
            elif truth(value):
                results.append(item)
        return results

    def binary(self, symbol, left, right):
        if symbol in ("==", "!="):
            left = left.file if isinstance(left, _Context) else left
            right = right.file if isinstance(right, _Context) else right
            matched = equal(self.view, self.file.path, left, right)
            return matched if symbol == "==" else not matched
        if symbol in _COMPARISONS:
            if isinstance(left, str) and isinstance(right, str):
                return _COMPARISONS[symbol](left, right)
            left_kind, lhs = order_key(left)
            right_kind, rhs = order_key(right)
            return left_kind == right_kind and left_kind in ("string", "number", "date", "duration") and (
                _COMPARISONS[symbol](lhs, rhs))
        if isinstance(left, date) and symbol in ("+", "-"):
            if isinstance(right, date):
                return Duration(seconds=epoch(left) - epoch(right)) if symbol == "-" else None
            duration = parse_duration(right)
            return offset(left, duration if symbol == "+" else duration.scale(-1)) if duration else None
        if isinstance(left, Duration):
            if isinstance(right, Duration):
                if symbol == "/":
                    divisor = right.total_seconds()
                    return left.total_seconds() / divisor if divisor else None
                if symbol in ("+", "-"):
                    sign = 1 if symbol == "+" else -1
                    return Duration(left.months + sign * right.months, left.seconds + sign * right.seconds)
            if numeric(right) and symbol in ("*", "/"):
                return left.scale(right if symbol == "*" else 1 / right) if symbol == "*" or right else None
            if isinstance(right, date) and symbol == "+":
                return offset(right, left)
        if numeric(left) and numeric(right):
            try:
                result = _MATH[symbol](left, right)
                return result if type(result) is int or math.isfinite(result) else None
            except (ArithmeticError, ValueError):
                return None
        if symbol == "+" and (isinstance(left, (str, LinkValue)) or isinstance(right, (str, LinkValue))):
            lhs, rhs = stringify(left), stringify(right)
            if len(lhs) + len(rhs) > 65536:
                raise VoiceError("This Bases formula produced too much text.")
            return lhs + rhs
        return None


class _Formulas:
    pass


class _Context:
    def __init__(self, file):
        self.file = file
