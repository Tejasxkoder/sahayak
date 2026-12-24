import pytest

from sahayak.core.money import format_money


@pytest.mark.parametrize(
    ("minor", "currency", "expected"),
    [
        (0, "INR", "₹0"),
        (99, "INR", "₹0.99"),
        (500, "INR", "₹5"),
        (99_900, "INR", "₹999"),
        (249_900, "INR", "₹2,499"),
        (1_000_000, "INR", "₹10,000"),
        (12_345_678, "INR", "₹1,23,456.78"),
        (1_000_000_000, "INR", "₹1,00,00,000"),
        (-500, "INR", "-₹5"),
        (4_999, "USD", "$49.99"),
        (123_456_789, "USD", "$1,234,567.89"),
        (1_000, "CHF", "CHF 10"),
    ],
)
def test_format_money(minor: int, currency: str, expected: str) -> None:
    assert format_money(minor, currency) == expected
