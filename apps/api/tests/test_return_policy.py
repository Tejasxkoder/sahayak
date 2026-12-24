"""The policy is pure, so these tests need no database and no app."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from sahayak.domain.returns import (
    Code,
    LineInput,
    OrderInput,
    PolicyInput,
    evaluate_return,
)
from sahayak.models.order import OrderStatus, PaymentStatus

NOW = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
KURTA = uuid.UUID(int=1)
DUPATTA = uuid.UUID(int=2)
POLICY = PolicyInput(return_window_days=10, auto_approve_limit_minor=200_000)


def line(item_id: uuid.UUID, name: str, total: int, **kwargs: object) -> LineInput:
    values: dict[str, object] = {
        "returnable": True,
        "non_returnable_reason": None,
        "refunded_minor": 0,
    } | kwargs
    return LineInput(id=item_id, name=name, line_total_minor=total, **values)  # type: ignore[arg-type]


def order(
    *lines: LineInput,
    status: OrderStatus = OrderStatus.delivered,
    payment: PaymentStatus = PaymentStatus.paid,
    delivered_days_ago: float | None = 4,
) -> OrderInput:
    delivered_at = None if delivered_days_ago is None else NOW - timedelta(days=delivered_days_ago)
    return OrderInput(
        number="SN-1001",
        status=status,
        payment_status=payment,
        delivered_at=delivered_at,
        lines=lines or (line(KURTA, "Linen Kurta", 249_900),),
    )


def codes(decision) -> list[Code]:  # type: ignore[no-untyped-def]
    return [finding.code for finding in decision.findings]


def test_a_delivered_paid_order_inside_the_window_is_eligible() -> None:
    decision = evaluate_return(order(), POLICY, now=NOW)
    assert decision.eligible
    assert decision.refundable_minor == 249_900
    assert decision.findings == ()
    assert decision.days_left == 6
    assert decision.window_ends_at == NOW + timedelta(days=6)


def test_amounts_above_the_limit_need_approval_and_the_limit_itself_does_not() -> None:
    above = evaluate_return(order(), POLICY, now=NOW)
    assert above.approval_required

    at_limit = evaluate_return(order(line(KURTA, "Linen Kurta", 200_000)), POLICY, now=NOW)
    assert at_limit.eligible and not at_limit.approval_required

    one_over = evaluate_return(order(line(KURTA, "Linen Kurta", 200_001)), POLICY, now=NOW)
    assert one_over.approval_required


def test_an_ineligible_request_never_asks_for_approval() -> None:
    decision = evaluate_return(order(delivered_days_ago=30), POLICY, now=NOW)
    assert not decision.eligible
    assert not decision.approval_required
    assert decision.refundable_minor == 0


@pytest.mark.parametrize(
    ("delivered_days_ago", "eligible"),
    [
        (0, True),
        (9.99, True),
        (10, True),  # the last moment of the window is still inside it
        (10 + 1 / 86400, False),  # one second later is not
        (11, False),
    ],
)
def test_window_boundary(delivered_days_ago: float, eligible: bool) -> None:
    decision = evaluate_return(order(delivered_days_ago=delivered_days_ago), POLICY, now=NOW)
    assert decision.eligible is eligible
    if not eligible:
        assert codes(decision) == [Code.window_expired]
        assert decision.days_left == 0


def test_days_left_rounds_up() -> None:
    assert evaluate_return(order(delivered_days_ago=9.5), POLICY, now=NOW).days_left == 1
    assert evaluate_return(order(delivered_days_ago=0), POLICY, now=NOW).days_left == 10


def test_the_window_comes_from_the_workspace_setting() -> None:
    short = PolicyInput(return_window_days=3, auto_approve_limit_minor=200_000)
    assert not evaluate_return(order(delivered_days_ago=4), short, now=NOW).eligible
    long = PolicyInput(return_window_days=30, auto_approve_limit_minor=200_000)
    assert evaluate_return(order(delivered_days_ago=20), long, now=NOW).eligible


def test_the_expiry_message_uses_the_workspace_timezone() -> None:
    # The window closed at 07:36 UTC on 14 Dec: afternoon in India, evening before in Los Angeles.
    late = order(delivered_days_ago=10.1)
    india = evaluate_return(late, POLICY, now=NOW)
    assert india.findings[0].message == "The 10-day return window closed on 14 Dec 2026."
    los_angeles = PolicyInput(10, 200_000, timezone="America/Los_Angeles")
    message = evaluate_return(late, los_angeles, now=NOW).findings[0].message
    assert message == "The 10-day return window closed on 13 Dec 2026."


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (OrderStatus.cancelled, Code.order_cancelled),
        (OrderStatus.placed, Code.not_delivered),
        (OrderStatus.packed, Code.not_delivered),
        (OrderStatus.shipped, Code.not_delivered),
    ],
)
def test_orders_that_were_not_delivered(status: OrderStatus, expected: Code) -> None:
    decision = evaluate_return(order(status=status, delivered_days_ago=None), POLICY, now=NOW)
    assert not decision.eligible
    assert codes(decision) == [expected]
    assert decision.window_ends_at is None and decision.days_left is None


def test_a_delivered_status_without_a_delivery_time_is_not_trusted() -> None:
    decision = evaluate_return(order(delivered_days_ago=None), POLICY, now=NOW)
    assert codes(decision) == [Code.not_delivered]


@pytest.mark.parametrize("payment", [PaymentStatus.pending, PaymentStatus.failed])
def test_unpaid_orders_cannot_be_refunded(payment: PaymentStatus) -> None:
    decision = evaluate_return(order(payment=payment), POLICY, now=NOW)
    assert codes(decision) == [Code.payment_not_received]


def test_every_order_level_problem_is_reported_together() -> None:
    decision = evaluate_return(
        order(payment=PaymentStatus.pending, delivered_days_ago=20), POLICY, now=NOW
    )
    assert codes(decision) == [Code.window_expired, Code.payment_not_received]


def test_a_final_sale_line_cannot_be_returned_but_the_others_can() -> None:
    decision = evaluate_return(
        order(
            line(KURTA, "Linen Kurta", 249_900),
            line(
                DUPATTA,
                "Printed Dupatta",
                89_900,
                returnable=False,
                non_returnable_reason="final-sale item",
            ),
        ),
        POLICY,
        now=NOW,
    )
    assert decision.eligible
    assert decision.refundable_minor == 249_900
    kurta, dupatta = decision.lines
    assert kurta.eligible and not dupatta.eligible
    assert dupatta.findings[0].code is Code.item_not_returnable
    assert "final-sale item" in dupatta.findings[0].message
    assert dupatta.findings[0].item_id == DUPATTA


def test_when_every_chosen_line_is_non_returnable_nothing_is_eligible() -> None:
    decision = evaluate_return(
        order(line(DUPATTA, "Printed Dupatta", 89_900, returnable=False)),
        POLICY,
        now=NOW,
    )
    assert not decision.eligible
    assert codes(decision) == [Code.item_not_returnable]


def test_a_partly_refunded_line_can_be_refunded_for_the_rest() -> None:
    decision = evaluate_return(
        order(line(KURTA, "Linen Kurta", 249_900, refunded_minor=100_000)), POLICY, now=NOW
    )
    assert decision.eligible
    assert decision.refundable_minor == 149_900


def test_a_fully_refunded_line_cannot_be_refunded_again() -> None:
    decision = evaluate_return(
        order(line(KURTA, "Linen Kurta", 249_900, refunded_minor=249_900)), POLICY, now=NOW
    )
    assert not decision.eligible
    assert codes(decision) == [Code.already_refunded]
    assert "₹2,499" in decision.findings[0].message


def test_asking_about_one_line_ignores_the_others() -> None:
    both = order(
        line(KURTA, "Linen Kurta", 249_900),
        line(DUPATTA, "Printed Dupatta", 89_900),
    )
    decision = evaluate_return(both, POLICY, now=NOW, item_ids=[DUPATTA])
    assert [item.item_id for item in decision.lines] == [DUPATTA]
    assert decision.refundable_minor == 89_900
    assert not decision.approval_required  # 899 rupees, under the limit


def test_asking_for_all_lines_is_the_default_for_none_and_for_an_empty_list() -> None:
    both = order(line(KURTA, "Linen Kurta", 249_900), line(DUPATTA, "Printed Dupatta", 89_900))
    for ids in (None, []):
        decision = evaluate_return(both, POLICY, now=NOW, item_ids=ids)
        assert decision.refundable_minor == 339_800


def test_repeated_item_ids_are_counted_once() -> None:
    decision = evaluate_return(order(), POLICY, now=NOW, item_ids=[KURTA, KURTA])
    assert decision.refundable_minor == 249_900
    assert len(decision.lines) == 1


def test_an_unknown_item_makes_the_whole_request_ineligible() -> None:
    stranger = uuid.UUID(int=99)
    decision = evaluate_return(order(), POLICY, now=NOW, item_ids=[KURTA, stranger])
    assert not decision.eligible
    assert not decision.approval_required
    assert codes(decision) == [Code.item_not_in_order]
    assert decision.findings[0].item_id == stranger
    # The valid line is still reported, so the caller can see what would have worked.
    assert decision.lines[0].eligible


def test_the_decision_is_the_same_however_often_it_is_asked() -> None:
    first = evaluate_return(order(), POLICY, now=NOW)
    assert evaluate_return(order(), POLICY, now=NOW) == first


def test_money_in_messages_follows_the_workspace_currency() -> None:
    usd = PolicyInput(10, 5_000, currency="USD")
    decision = evaluate_return(
        order(line(KURTA, "Linen Kurta", 4_999, refunded_minor=4_999)), usd, now=NOW
    )
    assert "$49.99" in decision.findings[0].message
