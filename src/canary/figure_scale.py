"""Track count dimensions and factors of 100 through reproduced arithmetic."""

from __future__ import annotations

import ast
from typing import NamedTuple

from .conversions import Unsupported, evaluate


class Scale(NamedTuple):
    """A quotient cancels like dimensions even when the counts have no unit label."""

    counts: int = 0
    hundreds: int = 0
    uncertain: bool = False

    def product(self, other: Scale, sign: int) -> Scale:
        """Add exponents for multiplication and subtract them for division."""
        counts = self.counts + sign * other.counts
        return Scale(counts, self.hundreds + sign * other.hundreds,
                     counts != 0 and (self.uncertain or other.uncertain))


COUNT = Scale(counts=1)
UNLABELLED = Scale(counts=1, uncertain=True)
RATIO = Scale()
PERCENTAGE = Scale(hundreds=1)


def _dimension(term: ast.expr, inputs: dict[str, Scale]) -> Scale:
    """Reduce the same arithmetic tree as the numeric check, without using its result as a unit."""
    if isinstance(term, ast.Name):
        return inputs[term.id]
    if isinstance(term, ast.UnaryOp):
        return _dimension(term.operand, inputs)
    if isinstance(term, ast.Call) and isinstance(term.func, ast.Name) and term.func.id == 'abs':
        return _dimension(term.args[0], inputs)
    if not any(isinstance(part, ast.Name) for part in ast.walk(term)):
        factor = abs(evaluate(ast.unparse(term), {}))
        return Scale(hundreds={100: 1, 0.01: -1}.get(factor, 0))
    if not isinstance(term, ast.BinOp):
        raise Unsupported('Function has no known percentage scale')
    a = _dimension(term.left, inputs)
    b = _dimension(term.right, inputs)
    if isinstance(term.op, (ast.Mult, ast.Div)):
        return a.product(b, 1 if isinstance(term.op, ast.Mult) else -1)
    if isinstance(term.op, (ast.Add, ast.Sub)):
        if isinstance(term.left, ast.Constant) and term.left.value == 0:
            return b
        if isinstance(term.right, ast.Constant) and term.right.value == 0:
            return a
        if a[:2] == b[:2]:
            return Scale(a.counts, a.hundreds, a.uncertain or b.uncertain)
        if not (a.uncertain or b.uncertain):
            raise ValueError('Incompatible units in a sum')
    raise Unsupported('The units do not establish a scale')


def percentage_scale(expression: str, inputs: dict[str, Scale]) -> bool | None:
    """Return None for a reproduced result whose scale needs the auditor's judgment."""
    try:
        result = _dimension(ast.parse(expression, mode='eval').body, inputs)
    except Unsupported:
        return None
    except ValueError:
        return False
    return None if result.uncertain else result.hundreds == 1
