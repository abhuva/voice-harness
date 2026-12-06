"""Extract Python source facts without loading project modules."""

import ast
from dataclasses import dataclass, field
from io import BytesIO
import tokenize


@dataclass
class Scope:
    parent: "Scope | None" = None
    symbol: str = ""
    bindings: dict = field(default_factory=dict)
    class_scope: "Scope | None" = None

    def bind(self, name, target=None):
        if name in self.bindings and self.bindings[name] != target:
            target = None
        self.bindings[name] = target

    def resolve(self, name):
        if name in self.bindings:
            return self.bindings[name]
        return self.parent.resolve(name) if self.parent else None

    def lexical_parent(self):
        return self.parent if self.class_scope is self else self


def dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return [node.id, *reversed(parts)] if isinstance(node, ast.Name) else []


class Facts(ast.NodeVisitor):
    def __init__(self):
        self.scope = Scope()
        self.symbols = []
        self.imports = []
        self.calls = []
        self.pending = []
        self.classes = {}

    def definition(self, node, kind):
        old = self.scope
        name = f"{old.symbol.split('@', 1)[0]}.{node.name}" if old.symbol else node.name
        symbol = f"{name}@{node.lineno}:{node.col_offset}"
        old.bind(node.name, ["local", symbol])
        self.symbols.append({"key": symbol, "name": name, "kind": kind, "line": node.lineno})
        # Decorators, defaults and class bases are evaluated in the enclosing scope.
        for expression in node.decorator_list:
            self.visit(expression)
        if kind == "class":
            for expression in [*node.bases, *node.keywords]:
                self.visit(expression)
            self.scope = Scope(old.lexical_parent(), symbol)
            self.scope.class_scope = self.scope
            self.classes[symbol] = self.scope
        else:
            args = node.args
            for expression in [*args.defaults, *(value for value in args.kw_defaults if value)]:
                self.visit(expression)
            owner = old if old.class_scope is old else None
            self.scope = Scope(old.lexical_parent(), symbol, class_scope=owner)
            for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
                if arg:
                    self.scope.bind(arg.arg)
            positional = [*args.posonlyargs, *args.args]
            if owner and positional and not any(dotted(d)[-1:] == ["staticmethod"] for d in node.decorator_list):
                receiver = positional[0].arg
                if receiver in ("self", "cls"):
                    self.scope.bindings[receiver] = ["receiver"]
        for statement in node.body:
            self.visit(statement)
        self.scope = old

    def visit_FunctionDef(self, node):
        self.definition(node, "function")

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        self.definition(node, "class")

    def visit_Import(self, node):
        for alias in node.names:
            self.imports.append([0, alias.name, "", node.lineno])
            name = alias.asname or alias.name.split(".")[0]
            self.scope.bind(name, ["import", 0, alias.name if alias.asname else name, ""])

    def visit_ImportFrom(self, node):
        for alias in node.names:
            module = node.module or ""
            self.imports.append([node.level, module, alias.name, node.lineno])
            self.scope.bind(alias.asname or alias.name, ["import", node.level, module, alias.name])

    def visit_Name(self, node):
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.scope.bind(node.id)

    def visit_Global(self, node):
        for name in node.names:
            self.scope.bind(name)

    visit_Nonlocal = visit_Global

    def visit_ExceptHandler(self, node):
        if node.name:
            self.scope.bind(node.name)
        self.generic_visit(node)

    def visit_MatchAs(self, node):
        if node.name:
            self.scope.bind(node.name)
        self.generic_visit(node)

    visit_MatchStar = visit_MatchAs

    def visit_MatchMapping(self, node):
        if node.rest:
            self.scope.bind(node.rest)
        self.generic_visit(node)

    def visit_Lambda(self, node):
        args = node.args
        for expression in [*args.defaults, *(value for value in args.kw_defaults if value)]:
            self.visit(expression)
        old = self.scope
        self.scope = Scope(old.lexical_parent(), old.symbol)
        for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
            if arg:
                self.scope.bind(arg.arg)
        self.visit(node.body)
        self.scope = old

    def comprehension(self, node):
        old = self.scope
        self.visit(node.generators[0].iter)
        self.scope = Scope(old.lexical_parent(), old.symbol)
        for index, generator in enumerate(node.generators):
            if index:
                self.visit(generator.iter)
            self.visit(generator.target)
            for condition in generator.ifs:
                self.visit(condition)
        for value in [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]:
            self.visit(value)
        self.scope = old

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = comprehension

    def visit_Call(self, node):
        self.pending.append((self.scope, dotted(node.func), node.lineno))
        self.generic_visit(node)

    def finish(self):
        for scope, parts, line in self.pending:
            target = scope.resolve(parts[0]) if parts else None
            if target == ["receiver"]:
                target = None
                method = scope.class_scope.bindings.get(parts[1]) if scope.class_scope and len(parts) == 2 else None
                if method and method[0] == "local":
                    target = ["inferred", method[1]]
                    parts = parts[:1]
            self.calls.append([scope.symbol, target, parts, line])
        return {"symbols": self.symbols, "imports": self.imports, "calls": self.calls,
                "exports": self.scope.bindings,
                "members": {key: scope.bindings for key, scope in self.classes.items()}, "error": None}


def decode_python(data):
    encoding, _ = tokenize.detect_encoding(BytesIO(data).readline)
    return data.decode(encoding)


def parse_python(data):
    try:
        tree = ast.parse(data)
        facts = Facts()
        facts.visit(tree)
        return facts.finish()
    except (SyntaxError, ValueError, UnicodeError, RecursionError) as exc:
        line = getattr(exc, "lineno", None)
        return {"symbols": [], "imports": [], "calls": [], "exports": {}, "members": {},
                "error": f"Python parse failed at line {line}." if line else "Python parse failed."}
