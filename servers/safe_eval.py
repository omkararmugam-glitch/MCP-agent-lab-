"""A restricted expression interpreter.

It never calls eval()/exec(). It walks a whitelisted subset of the Python AST:
literals, arithmetic, comparisons, boolean logic, conditional expressions,
lists/tuples, subscripts and calls to a fixed set of pure functions. There are no
names except whitelisted functions/constants, no attribute access at all (so no
dunder escapes), no imports, no comprehensions or lambdas. A deadline and an
operation budget bound CPU time; pow, repetition and big-int sizes are capped.
"""

from __future__ import annotations

import ast
import math
import operator
import time
from collections.abc import Callable
from typing import Any

MAX_SECONDS = 1.0
MAX_OPS = 100_000
MAX_SEQ = 10_000
MAX_INT_BITS = 4096
MAX_EXPR_CHARS = 2000


class EvalError(ValueError):
    pass


_BIN: dict[type, Callable[[Any, Any], Any]] = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
}
_UNARY: dict[type, Callable[[Any], Any]] = {ast.UAdd: operator.pos, ast.USub: operator.neg, ast.Not: operator.not_}
_CMP: dict[type, Callable[[Any, Any], Any]] = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Gt: operator.gt, ast.GtE: operator.ge, ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b,
}

NUMERIC_FUNCS: dict[str, Callable[..., Any]] = {
    "abs": abs, "round": round, "min": min, "max": max, "sqrt": math.sqrt, "log": math.log,
    "log10": math.log10, "exp": math.exp, "floor": math.floor, "ceil": math.ceil, "sin": math.sin,
    "cos": math.cos, "tan": math.tan,
}
PY_FUNCS: dict[str, Callable[..., Any]] = NUMERIC_FUNCS | {
    "len": len, "sum": sum, "sorted": sorted, "int": int, "float": float, "str": str, "bool": bool,
    "list": list, "range": range, "any": any, "all": all,
}
CONSTANTS = {"pi": math.pi, "e": math.e, "True": True, "False": False, "None": None}


class _Interp:
    def __init__(self, funcs: dict[str, Callable[..., Any]], numeric_only: bool) -> None:
        self.funcs = funcs
        self.numeric_only = numeric_only
        self.deadline = time.monotonic() + MAX_SECONDS
        self.ops = 0

    def tick(self) -> None:
        self.ops += 1
        if self.ops > MAX_OPS or time.monotonic() > self.deadline:
            raise EvalError("evaluation exceeded the CPU/time limit")

    def check(self, v: Any) -> Any:
        if isinstance(v, int) and not isinstance(v, bool) and v.bit_length() > MAX_INT_BITS:
            raise EvalError("integer result too large")
        if isinstance(v, (str, list, tuple, range)) and len(v) > MAX_SEQ:
            raise EvalError("sequence result too large")
        if self.numeric_only and not isinstance(v, (int, float)):
            raise EvalError("calculator expressions must produce numbers")
        return v

    def ev(self, node: ast.AST) -> Any:  # noqa: C901 - a flat dispatcher is clearest here
        self.tick()
        if isinstance(node, ast.Expression):
            return self.ev(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)) or (not self.numeric_only and isinstance(node.value, (str, bool))):
                return node.value
            if node.value is None and not self.numeric_only:
                return None
            raise EvalError(f"literal of type {type(node.value).__name__} not allowed")
        if isinstance(node, ast.Name):
            if node.id in CONSTANTS and (not self.numeric_only or node.id in ("pi", "e")):
                return CONSTANTS[node.id]
            raise EvalError(f"name {node.id!r} is not allowed")
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
            a, b = self.ev(node.left), self.ev(node.right)
            if isinstance(node.op, ast.Pow) and isinstance(b, (int, float)) and abs(b) > 1000:
                raise EvalError("exponent too large")
            if isinstance(node.op, ast.Mult) and (isinstance(a, (str, list, tuple)) or isinstance(b, (str, list, tuple))):
                n = b if isinstance(a, (str, list, tuple)) else a
                seq = a if isinstance(a, (str, list, tuple)) else b
                if isinstance(n, int) and len(seq) * n > MAX_SEQ:
                    raise EvalError("sequence repetition too large")
            try:
                return self.check(_BIN[type(node.op)](a, b))
            except (ZeroDivisionError, OverflowError, TypeError) as e:
                raise EvalError(str(e)) from e
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            return self.check(_UNARY[type(node.op)](self.ev(node.operand)))
        if isinstance(node, ast.BoolOp):
            vals = [self.ev(v) for v in node.values]
            out = all(vals) if isinstance(node.op, ast.And) else any(vals)
            return out if not self.numeric_only else int(out)
        if isinstance(node, ast.Compare):
            left = self.ev(node.left)
            for op, comp in zip(node.ops, node.comparators, strict=True):
                if type(op) not in _CMP:
                    raise EvalError("comparison operator not allowed")
                right = self.ev(comp)
                if not _CMP[type(op)](left, right):
                    return False if not self.numeric_only else 0
                left = right
            return True if not self.numeric_only else 1
        if isinstance(node, ast.IfExp):
            return self.ev(node.body) if self.ev(node.test) else self.ev(node.orelse)
        if isinstance(node, (ast.List, ast.Tuple)) and not self.numeric_only:
            items = [self.ev(e) for e in node.elts]
            return self.check(items if isinstance(node, ast.List) else tuple(items))
        if isinstance(node, ast.Subscript) and not self.numeric_only:
            target = self.ev(node.value)
            if isinstance(node.slice, ast.Slice):
                parts = [self.ev(p) if p is not None else None for p in (node.slice.lower, node.slice.upper, node.slice.step)]
                return target[slice(*parts)]
            try:
                return target[self.ev(node.slice)]
            except (IndexError, KeyError, TypeError) as e:
                raise EvalError(str(e)) from e
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in self.funcs:
                raise EvalError("only whitelisted functions may be called")
            if node.keywords:
                raise EvalError("keyword arguments are not allowed")
            args = [self.ev(a) for a in node.args]
            for a in args:
                if isinstance(a, range) and len(a) > MAX_SEQ:
                    raise EvalError("range too large")
            try:
                return self.check(self.funcs[node.func.id](*args))
            except (ValueError, TypeError, OverflowError) as e:
                raise EvalError(f"{node.func.id}: {e}") from e
        raise EvalError(f"syntax not allowed: {type(node).__name__}")


def safe_eval(expression: str, numeric_only: bool = False) -> Any:
    if not isinstance(expression, str) or not expression.strip():
        raise EvalError("expression must be a non-empty string")
    if len(expression) > MAX_EXPR_CHARS:
        raise EvalError(f"expression longer than {MAX_EXPR_CHARS} characters")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError as e:
        raise EvalError(f"invalid syntax: {e.msg}") from e
    interp = _Interp(NUMERIC_FUNCS if numeric_only else PY_FUNCS, numeric_only)
    result = interp.ev(tree)
    if isinstance(result, range):
        result = list(result)
    return result
