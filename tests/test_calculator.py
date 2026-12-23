"""The calculator of the calculate tool: safe arithmetic, never eval()."""

import pytest

from rulebook.calculator import CalculationError, evaluate, format_number


@pytest.mark.parametrize(("expression", "values", "expected"), [
    ("height / slope", {"height": 1, "slope": 0.06}, 16.666666666666668),
    ("ceil(area / density)", {"area": 401, "density": 10}, 41),
    ("max(1.2, people / 160)", {"people": 300}, 1.875),
    ("-a + 2 ** 3 % 5", {"a": 1}, 2),
    ("sqrt(16) + abs(-2) + round(2.6) + floor(1.9) + min(3, 4)", {}, 13),
])
def test_evaluates(expression, values, expected):
    assert evaluate(expression, values) == pytest.approx(expected)


@pytest.mark.parametrize(("expression", "values", "message"), [
    ("__import__('os')", {}, "not allowed"),
    ("a.b", {"a": 1}, "not allowed"),
    ("x * 2", {}, "Unknown name 'x'"),
    ("1 / 0", {}, "cannot be computed"),
    ("10 ** 1000", {}, "Exponents"),
    ("1 +", {}, "not a valid expression"),
    ("1" * 400, {}, "longer than"),
])
def test_refuses(expression, values, message):
    with pytest.raises(CalculationError, match=message):
        evaluate(expression, values)


def test_format_number():
    assert format_number(16.666666) == "16.6667"
    assert format_number(3.0) == "3"
    assert format_number(-0.00001) == "0"
