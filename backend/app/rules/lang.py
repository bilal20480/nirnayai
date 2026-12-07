"""Rule expression language: tokenizer, recursive-descent parser, static checker, closure compiler.

Closed grammar (docs/09 §3): no attribute access, no arbitrary calls, no eval. A missing fact is
UNKNOWN and propagates with Kleene three-valued logic, so missing data can never make a rule pass.
Parse and check once per rule-set version; evaluating a compiled rule is one closure call per node.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

MAX_LEN, MAX_DEPTH = 600, 40


class _Unknown:
    __slots__ = ()

    def __repr__(self) -> str:
        return "UNKNOWN"

    def __bool__(self) -> bool:  # never let UNKNOWN silently act as False
        raise TypeError("UNKNOWN has no truth value")


U = _Unknown()


class RuleSyntaxError(ValueError):
    def __init__(self, message: str, pos: int | None = None) -> None:
        super().__init__(message if pos is None else f"{message} (at character {pos + 1})")
        self.pos = pos


_TOKEN = re.compile(r"""
    (?P<ws>\s+)
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<str>"[^"\\]*"|'[^'\\]*')
  | (?P<op>==|!=|<=|>=|<|>|\+|-|\*|/|\(|\)|\[|\]|,)
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)
""", re.VERBOSE)
KEYWORDS = {"and", "or", "not", "in", "true", "false"}
FUNCS = {"min", "max", "abs", "known", "missing", "coalesce"}


@dataclass
class Tok:
    kind: str
    value: str
    pos: int


def tokenize(src: str) -> list[Tok]:
    if len(src) > MAX_LEN:
        raise RuleSyntaxError(f"Expression is longer than {MAX_LEN} characters")
    out, i = [], 0
    while i < len(src):
        m = _TOKEN.match(src, i)
        if not m:
            raise RuleSyntaxError(f"Unexpected character {src[i]!r}", i)
        kind = m.lastgroup
        if kind != "ws":
            v = m.group()
            if kind == "name" and v in KEYWORDS:
                kind = "kw"
            out.append(Tok(kind, v, i))
        i = m.end()
    out.append(Tok("end", "", len(src)))
    return out


# AST nodes are tuples: ("num", v) ("str", v) ("bool", v) ("fact", path) ("list", [nodes])
# ("call", fname, [nodes]) ("neg", n) ("not", n) ("and", [nodes]) ("or", [nodes]) ("bin", op, a, b)
class Parser:
    def __init__(self, src: str) -> None:
        self.toks, self.i, self.depth = tokenize(src), 0, 0

    @property
    def t(self) -> Tok:
        return self.toks[self.i]

    def eat(self, kind: str, value: str | None = None) -> Tok:
        t = self.t
        if t.kind != kind or (value is not None and t.value != value):
            want = value or kind
            raise RuleSyntaxError(f"Expected {want!r} but found {t.value or 'end of expression'!r}", t.pos)
        self.i += 1
        return t

    def at(self, kind: str, value: str | None = None) -> bool:
        return self.t.kind == kind and (value is None or self.t.value == value)

    def parse(self):
        node = self.or_()
        if not self.at("end"):
            raise RuleSyntaxError(f"Unexpected {self.t.value!r}", self.t.pos)
        return node

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise RuleSyntaxError("Expression is nested too deeply", self.t.pos)

    def or_(self):
        parts = [self.and_()]
        while self.at("kw", "or"):
            self.i += 1
            parts.append(self.and_())
        return parts[0] if len(parts) == 1 else ("or", parts)

    def and_(self):
        parts = [self.not_()]
        while self.at("kw", "and"):
            self.i += 1
            parts.append(self.not_())
        return parts[0] if len(parts) == 1 else ("and", parts)

    def not_(self):
        if self.at("kw", "not"):
            self.i += 1
            self._enter()
            n = ("not", self.not_())
            self.depth -= 1
            return n
        return self.cmp()

    def cmp(self):
        left = self.sum()
        if self.t.kind == "op" and self.t.value in ("==", "!=", "<", "<=", ">", ">="):
            op = self.t.value
            self.i += 1
            return ("bin", op, left, self.sum())
        if self.at("kw", "in"):
            self.i += 1
            return ("bin", "in", left, self.sum())
        if self.at("kw", "not") and self.toks[self.i + 1].kind == "kw" and self.toks[self.i + 1].value == "in":
            self.i += 2
            return ("bin", "not in", left, self.sum())
        return left

    def sum(self):
        node = self.term()
        while self.t.kind == "op" and self.t.value in ("+", "-"):
            op = self.t.value
            self.i += 1
            node = ("bin", op, node, self.term())
        return node

    def term(self):
        node = self.unary()
        while self.t.kind == "op" and self.t.value in ("*", "/"):
            op = self.t.value
            self.i += 1
            node = ("bin", op, node, self.unary())
        return node

    def unary(self):
        if self.at("op", "-"):
            self.i += 1
            self._enter()
            n = ("neg", self.unary())
            self.depth -= 1
            return n
        return self.atom()

    def atom(self):
        t = self.t
        if t.kind == "num":
            self.i += 1
            return ("num", float(t.value) if "." in t.value else int(t.value))
        if t.kind == "str":
            self.i += 1
            return ("str", t.value[1:-1])
        if t.kind == "kw" and t.value in ("true", "false"):
            self.i += 1
            return ("bool", t.value == "true")
        if t.kind == "op" and t.value == "(":
            self.i += 1
            self._enter()
            n = self.or_()
            self.depth -= 1
            self.eat("op", ")")
            return n
        if t.kind == "op" and t.value == "[":
            self.i += 1
            items = []
            if not self.at("op", "]"):
                items.append(self.or_())
                while self.at("op", ","):
                    self.i += 1
                    items.append(self.or_())
            self.eat("op", "]")
            return ("list", items)
        if t.kind == "name":
            self.i += 1
            if self.at("op", "("):
                if t.value not in FUNCS:
                    raise RuleSyntaxError(f"Unknown function {t.value!r}", t.pos)
                self.i += 1
                args = []
                if not self.at("op", ")"):
                    args.append(self.or_())
                    while self.at("op", ","):
                        self.i += 1
                        args.append(self.or_())
                self.eat("op", ")")
                return ("call", t.value, args, t.pos)
            return ("fact", t.value, t.pos)
        raise RuleSyntaxError(f"Unexpected {t.value or 'end of expression'!r}", t.pos)


def parse(src: str):
    return Parser(src).parse()


# ---------------------------------------------------------------------------- static checks
NUM, STR, BOOL, LIST, ANY = "number", "string", "bool", "list", "any"


@dataclass
class Checked:
    type: str
    facts: set[str] = field(default_factory=set)


def check(node, schema: dict[str, str]) -> Checked:
    """Type-check against {fact: type}; returns the expression type and the facts it reads."""
    k = node[0]
    if k == "num":
        return Checked(NUM)
    if k == "str":
        return Checked(STR)
    if k == "bool":
        return Checked(BOOL)
    if k == "fact":
        if node[1] not in schema:
            raise RuleSyntaxError(f"Unknown fact {node[1]!r}", node[2])
        return Checked(schema[node[1]], {node[1]})
    if k == "list":
        parts = [check(n, schema) for n in node[1]]
        types = {p.type for p in parts}
        if len(types) > 1:
            raise RuleSyntaxError("A list must hold values of one type")
        return Checked(LIST + ":" + (types.pop() if types else ANY), set().union(*[p.facts for p in parts]) if parts else set())
    if k == "neg":
        c = check(node[1], schema)
        _need(c, NUM, "-")
        return Checked(NUM, c.facts)
    if k == "not":
        c = check(node[1], schema)
        _need(c, BOOL, "not")
        return Checked(BOOL, c.facts)
    if k in ("and", "or"):
        cs = [check(n, schema) for n in node[1]]
        for c in cs:
            _need(c, BOOL, k)
        return Checked(BOOL, set().union(*[c.facts for c in cs]))
    if k == "call":
        name, args = node[1], [check(n, schema) for n in node[2]]
        facts = set().union(*[a.facts for a in args]) if args else set()
        if name in ("known", "missing"):
            if len(node[2]) != 1 or node[2][0][0] != "fact":
                raise RuleSyntaxError(f"{name}() takes one fact", node[3])
            return Checked(BOOL, facts)
        if name == "abs":
            if len(args) != 1:
                raise RuleSyntaxError("abs() takes one value", node[3])
            _need(args[0], NUM, "abs")
            return Checked(NUM, facts)
        if name in ("min", "max"):
            if len(args) < 2:
                raise RuleSyntaxError(f"{name}() takes two or more values", node[3])
            for a in args:
                _need(a, NUM, name)
            return Checked(NUM, facts)
        if name == "coalesce":
            if len(args) < 2:
                raise RuleSyntaxError("coalesce() takes two or more values", node[3])
            types = {a.type for a in args}
            if len(types) > 1:
                raise RuleSyntaxError("coalesce() values must have one type", node[3])
            return Checked(types.pop(), facts)
    if k == "bin":
        op, a, b = node[1], check(node[2], schema), check(node[3], schema)
        facts = a.facts | b.facts
        if op in ("+", "-", "*", "/"):
            _need(a, NUM, op)
            _need(b, NUM, op)
            return Checked(NUM, facts)
        if op in ("in", "not in"):
            if not b.type.startswith(LIST):
                raise RuleSyntaxError(f"The right side of '{op}' must be a list")
            elem = b.type.split(":", 1)[1]
            if elem != ANY and a.type != elem:
                raise RuleSyntaxError(f"Cannot look for a {a.type} in a list of {elem}s")
            return Checked(BOOL, facts)
        if op in ("<", "<=", ">", ">="):
            _need(a, NUM, op)
            _need(b, NUM, op)
            return Checked(BOOL, facts)
        if a.type != b.type:
            raise RuleSyntaxError(f"Cannot compare a {a.type} with a {b.type} using '{op}'")
        return Checked(BOOL, facts)
    raise RuleSyntaxError(f"Unsupported expression {k}")


def _need(c: Checked, t: str, op: str) -> None:
    if c.type != t:
        raise RuleSyntaxError(f"'{op}' needs a {t}, not a {c.type}")


# ---------------------------------------------------------------------------- compile
Fn = Callable[[dict[str, Any]], Any]


def _kleene_and(fns: list[Fn]) -> Fn:
    def f(x):
        unknown = False
        for g in fns:
            v = g(x)
            if v is U:
                unknown = True
            elif v is False:
                return False  # short-circuit: false and anything is false
        return U if unknown else True
    return f


def _kleene_or(fns: list[Fn]) -> Fn:
    def f(x):
        unknown = False
        for g in fns:
            v = g(x)
            if v is U:
                unknown = True
            elif v is True:
                return True
        return U if unknown else False
    return f


_BIN = {
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b, "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b, ">=": lambda a, b: a >= b, "+": lambda a, b: a + b, "-": lambda a, b: a - b,
    "*": lambda a, b: a * b, "/": lambda a, b: U if b == 0 else a / b,
}


def compile_node(node) -> Fn:
    k = node[0]
    if k in ("num", "str", "bool"):
        v = node[1]
        return lambda x: v
    if k == "fact":
        path = node[1]

        def fact(x):
            v = x.get(path)
            return U if v is None else v
        return fact
    if k == "list":
        items = [compile_node(n) for n in node[1]]
        return lambda x: [g(x) for g in items]
    if k == "neg":
        g = compile_node(node[1])
        return lambda x: U if (v := g(x)) is U else -v
    if k == "not":
        g = compile_node(node[1])
        return lambda x: U if (v := g(x)) is U else (not v)
    if k == "and":
        return _kleene_and([compile_node(n) for n in node[1]])
    if k == "or":
        return _kleene_or([compile_node(n) for n in node[1]])
    if k == "call":
        name = node[1]
        if name in ("known", "missing"):
            path = node[2][0][1]
            want = name == "known"
            return lambda x: (x.get(path) is not None) is want
        args = [compile_node(n) for n in node[2]]
        if name == "coalesce":
            def co(x):
                for g in args:
                    v = g(x)
                    if v is not U:
                        return v
                return U
            return co
        fn = {"min": min, "max": max, "abs": abs}[name]

        def call(x):
            vals = [g(x) for g in args]
            return U if any(v is U for v in vals) else fn(*vals)
        return call
    if k == "bin":
        op, a, b = node[1], compile_node(node[2]), compile_node(node[3])
        if op in ("in", "not in"):
            neg = op == "not in"

            def member(x):
                v, items = a(x), b(x)
                if v is U:
                    return U
                if v in items:
                    return not neg
                return U if any(i is U for i in items) else neg
            return member
        f = _BIN[op]

        def binary(x):
            va, vb = a(x), b(x)
            if va is U or vb is U:
                return U
            return f(va, vb)
        return binary
    raise RuleSyntaxError(f"Unsupported expression {k}")


def compile_expr(src: str, schema: dict[str, str], want: str = BOOL) -> tuple[Fn, set[str]]:
    tree = parse(src)
    c = check(tree, schema)
    if want and c.type != want:
        raise RuleSyntaxError(f"The expression must give a {want}, not a {c.type}")
    return compile_node(tree), c.facts
