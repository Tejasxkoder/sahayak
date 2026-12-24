"""The return policy, asked through the API, against the example orders.

The clock is frozen at NOW (14 Dec 2026, 10:00 UTC), so "delivered 4 days ago" is exact. The
default workspace has a 10-day window and a 2,000 rupee auto-approve limit.
"""

import uuid
from typing import Any

import httpx

from support import API, NOW, bearer, eligibility, find_order

Team = dict[str, dict[str, Any]]


def codes(answer: dict[str, Any]) -> set[str]:
    return {finding["code"] for finding in answer["findings"]}


async def test_a_recent_delivery_can_be_returned_but_a_person_must_approve(
    client: httpx.AsyncClient, store: Team
) -> None:
    order = await find_order(client, store["agent"], "SN-48213")
    answer = await eligibility(client, store["agent"], order)
    assert answer["eligible"] is True
    assert answer["refundable_minor"] == 249_900
    assert answer["approval_required"] is True  # 2,499 is over the 2,000 limit
    assert answer["auto_approve_limit_minor"] == 200_000
    assert answer["return_window_days"] == 10
    assert answer["days_left"] == 6
    assert answer["window_ends_at"].startswith("2026-12-20T10:00:00")
    assert answer["currency"] == "INR"
    assert answer["findings"] == []
    assert answer["order_number"] == "SN-48213"


async def test_the_limit_itself_does_not_need_approval(
    client: httpx.AsyncClient, store: Team
) -> None:
    order = await find_order(client, store["owner"], "SN-48213")
    owner = bearer(store["owner"])
    await client.patch(
        f"{API}/workspace", headers=owner, json={"auto_approve_limit_minor": 249_900}
    )
    answer = await eligibility(client, store["owner"], order)
    assert answer["eligible"] is True and answer["approval_required"] is False


async def test_a_small_refund_is_approved_by_the_system(
    client: httpx.AsyncClient, store: Team
) -> None:
    order = await find_order(client, store["viewer"], "SN-47980")  # canvas sneakers, 1,999
    answer = await eligibility(client, store["viewer"], order)
    assert answer["eligible"] is True
    assert answer["refundable_minor"] == 199_900
    assert answer["approval_required"] is False


async def test_one_day_left_is_still_inside_the_window(
    client: httpx.AsyncClient, store: Team
) -> None:
    order = await find_order(client, store["viewer"], "SN-47901")
    answer = await eligibility(client, store["viewer"], order)
    assert answer["eligible"] is True
    assert answer["days_left"] == 1


async def test_the_day_after_the_window_is_too_late(client: httpx.AsyncClient, store: Team) -> None:
    order = await find_order(client, store["viewer"], "SN-47802")  # delivered 11 days ago
    answer = await eligibility(client, store["viewer"], order)
    assert answer["eligible"] is False
    assert answer["refundable_minor"] == 0
    assert answer["approval_required"] is False
    assert answer["days_left"] == 0
    assert codes(answer) == {"window_expired"}
    (finding,) = answer["findings"]
    assert "10-day return window closed on 13 Dec 2026" in finding["message"]
    assert finding["item_id"] is None


async def test_an_order_that_has_not_arrived_cannot_be_returned_yet(
    client: httpx.AsyncClient, store: Team
) -> None:
    for number in ("SN-48190", "SN-48201", "SN-48177"):  # shipped, placed, packed
        answer = await eligibility(
            client, store["viewer"], await find_order(client, store["viewer"], number)
        )
        assert answer["eligible"] is False, number
        assert codes(answer) == {"not_delivered"}, number
        assert answer["window_ends_at"] is None and answer["days_left"] is None


async def test_a_cancelled_order_has_nothing_to_return(
    client: httpx.AsyncClient, store: Team
) -> None:
    order = await find_order(client, store["viewer"], "SN-47750")
    answer = await eligibility(client, store["viewer"], order)
    assert answer["eligible"] is False
    assert codes(answer) == {"order_cancelled"}


async def test_a_mixed_order_refunds_only_the_returnable_line(
    client: httpx.AsyncClient, store: Team
) -> None:
    order = await find_order(client, store["viewer"], "SN-48105")
    answer = await eligibility(client, store["viewer"], order)
    assert answer["eligible"] is True
    assert answer["refundable_minor"] == 159_900  # the denim skirt, not the final-sale dupatta
    assert answer["approval_required"] is False

    lines = {line["name"]: line for line in answer["lines"]}
    assert lines["Denim Skirt"]["eligible"] is True
    dupatta = lines["Printed Dupatta"]
    assert dupatta["eligible"] is False and dupatta["refundable_minor"] == 0
    assert [f["code"] for f in dupatta["findings"]] == ["item_not_returnable"]
    assert "final-sale item" in dupatta["findings"][0]["message"]
    assert dupatta["findings"][0]["item_id"] == dupatta["item_id"]


async def test_asking_only_about_the_final_sale_line_is_a_no(
    client: httpx.AsyncClient, store: Team
) -> None:
    order = await find_order(client, store["viewer"], "SN-48105")
    dupatta = next(item for item in order["items"] if item["name"] == "Printed Dupatta")
    answer = await eligibility(client, store["viewer"], order, dupatta["id"])
    assert answer["eligible"] is False
    assert codes(answer) == {"item_not_returnable"}
    assert [line["name"] for line in answer["lines"]] == ["Printed Dupatta"]


async def test_a_line_refunded_before_is_not_refunded_twice(
    client: httpx.AsyncClient, store: Team
) -> None:
    order = await find_order(client, store["viewer"], "SN-47877")
    answer = await eligibility(client, store["viewer"], order)
    assert answer["eligible"] is True
    assert answer["refundable_minor"] == 179_900  # only the chinos are left
    lines = {line["name"]: line for line in answer["lines"]}
    assert [f["code"] for f in lines["Linen Shirt"]["findings"]] == ["already_refunded"]
    assert lines["Chino Trousers"]["eligible"] is True

    linen = next(item for item in order["items"] if item["name"] == "Linen Shirt")
    only_linen = await eligibility(client, store["viewer"], order, linen["id"])
    assert only_linen["eligible"] is False
    assert codes(only_linen) == {"already_refunded"}


async def test_a_line_that_is_not_in_the_order_makes_the_whole_ask_a_no(
    client: httpx.AsyncClient, store: Team
) -> None:
    order = await find_order(client, store["viewer"], "SN-48213")
    stranger = str(uuid.uuid4())
    answer = await eligibility(client, store["viewer"], order, order["items"][0]["id"], stranger)
    assert answer["eligible"] is False
    assert codes(answer) == {"item_not_in_order"}
    assert answer["findings"][0]["item_id"] == stranger


async def test_the_workspace_policy_is_what_counts(client: httpx.AsyncClient, store: Team) -> None:
    owner = bearer(store["owner"])
    order = await find_order(client, store["owner"], "SN-47802")  # delivered 11 days ago
    assert (await eligibility(client, store["owner"], order))["eligible"] is False

    await client.patch(f"{API}/workspace", headers=owner, json={"return_window_days": 14})
    answer = await eligibility(client, store["owner"], order)
    assert answer["eligible"] is True
    assert answer["return_window_days"] == 14
    assert answer["days_left"] == 3
    assert answer["approval_required"] is True  # 4,499 is over the limit

    await client.patch(
        f"{API}/workspace", headers=owner, json={"auto_approve_limit_minor": 500_000}
    )
    assert (await eligibility(client, store["owner"], order))["approval_required"] is False


async def test_the_answer_is_the_same_for_every_role_and_changes_nothing(
    client: httpx.AsyncClient, store: Team
) -> None:
    order = await find_order(client, store["owner"], "SN-48213")
    answers = [await eligibility(client, store[role], order) for role in store]
    assert all(answer == answers[0] for answer in answers)
    after = await find_order(client, store["owner"], "SN-48213")
    assert after == order  # asking is not requesting a refund


async def test_the_clock_is_what_moves_the_window(
    app: Any, client: httpx.AsyncClient, store: Team
) -> None:
    from datetime import timedelta

    from sahayak.api.deps import get_now

    order = await find_order(client, store["viewer"], "SN-48213")
    app.dependency_overrides[get_now] = lambda: NOW + timedelta(days=6, seconds=1)
    answer = await eligibility(client, store["viewer"], order)
    assert answer["eligible"] is False and codes(answer) == {"window_expired"}

    app.dependency_overrides[get_now] = lambda: NOW + timedelta(days=6)  # the last instant
    assert (await eligibility(client, store["viewer"], order))["eligible"] is True


async def test_bad_item_ids_are_rejected(client: httpx.AsyncClient, store: Team) -> None:
    order = await find_order(client, store["viewer"], "SN-48213")
    response = await client.get(
        f"{API}/orders/{order['id']}/return-eligibility",
        headers=bearer(store["viewer"]),
        params={"item_id": "not-a-uuid"},
    )
    assert response.status_code == 422
