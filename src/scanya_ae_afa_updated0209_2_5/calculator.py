"""Safe evaluation of the arithmetic expressions of the calculate tool (agent.py; no Streamlit code).

The model writes a formula with named inputs, e.g. "height / slope" with height = 1 and
slope = 0.06, and this module computes it. It never calls eval(): the expression is parsed
with Python's ast module and only these parts are allowed:
- numbers and the names of the inputs;
- + - * / ** % and brackets, a leading minus;
- the functions in FUNCTIONS (min, max, round, ceil, floor, sqrt, abs).
Anything else (attributes, strings, other functions ...) is refused with a CalculationError
whose message tells the model what to correct.

Public: CalculationError, FUNCTIONS, evaluate(), format_number().
"""

import ast
import math
import operator

MAX_EXPRESSION_LENGTH = 300
MAX_EXPONENT = 100  # Keeps "10 ** 10 ** 10" from running for ever.

FUNCTIONS = {
    "min": min,
    "max": max,
    "round": round,
    "ceil": math.ceil,
    "floor": math.floor,
    "sqrt": math.sqrt,
    "abs": abs,
}

_BINARY = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.Mod: operator.mod,
}
_UNARY = {ast.USub: operator.neg, ast.UAdd: operator.pos}


class CalculationError(ValueError):
    """The expression cannot be computed; the message says why, for the model."""


def evaluate(expression: str, values: dict[str, float]) -> float:
    """Compute `expression` with the named `values`.

    Raises:
        CalculationError: if the expression is too long, not valid, uses something that is not
            allowed or an unknown name, or cannot be computed (division by zero ...).
    """
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise CalculationError(f"The expression is longer than {MAX_EXPRESSION_LENGTH} characters.")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError:
        raise CalculationError(f"'{expression}' is not a valid expression.") from None
    try:
        result = float(_evaluate(tree.body, values))
    except CalculationError:
        raise
    # E.g. a division by zero, sqrt(-1), or min() with no arguments.
    except (ZeroDivisionError, OverflowError, ValueError, TypeError) as error:
        raise CalculationError(f"It cannot be computed: {error}.") from None
    if not math.isfinite(result):
        raise CalculationError("The result is too large.")
    return result


def _evaluate(node: ast.AST, values: dict[str, float]) -> float:
    """Compute one node of the parsed expression (recursively)."""
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in values:
            raise CalculationError(f"Unknown name '{node.id}': give it as an input.")
        return values[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        left, right = _evaluate(node.left, values), _evaluate(node.right, values)
        if isinstance(node.op, ast.Pow) and abs(right) > MAX_EXPONENT:
            raise CalculationError(f"Exponents larger than {MAX_EXPONENT} are not allowed.")
        return _BINARY[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_evaluate(node.operand, values))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCTIONS and not node.keywords:
        return FUNCTIONS[node.func.id](*[_evaluate(argument, values) for argument in node.args])
    allowed = ", ".join(FUNCTIONS)
    raise CalculationError(
        f"'{ast.unparse(node)}' is not allowed. Use numbers, the input names, + - * / ** %, "
        f"brackets and the functions {allowed}."
    )


def format_number(value: float) -> str:
    """A result as a short text: at most 4 decimals, no trailing zeros ("16.6667", "3")."""
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text
