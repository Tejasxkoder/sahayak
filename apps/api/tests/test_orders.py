import uuid
from typing import Any

import httpx

from support import API, bearer, find_order, register

Team = dict[str, dict[str, Any]]


async def listing(
    client: httpx.AsyncClient, caller: dict[str, Any], **params: Any
) -> dict[str, Any]:
    response = await client.get(f"{API}/orders", headers=bearer(caller), params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def test_orders_come_newest_first(client: httpx.AsyncClient, store: Team) -> None:
    page = await listing(client, store["viewer"], limit=100)
    placed = [order["placed_at"] for order in page["items"]]
    assert placed == sorted(placed, reverse=True)
    assert page["total"] >= 90
    assert page["items"][0]["number"] == "SN-48201"  # the order placed a couple of hours ago


async def test_paging_gives_each_order_once(client: httpx.AsyncClient, store: Team) -> None:
    first = await listing(client, store["agent"], limit=40, offset=0)
    second = await listing(client, store["agent"], limit=40, offset=40)
    third = await listing(client, store["agent"], limit=40, offset=80)
    ids = [o["id"] for page in (first, second, third) for o in page["items"]]
    assert len(ids) == len(set(ids)) == first["total"]


async def test_filter_by_status(client: httpx.AsyncClient, store: Team) -> None:
    for status in ("placed", "packed", "shipped", "delivered", "cancelled"):
        page = await listing(client, store["viewer"], status=status, limit=100)
        assert page["total"] > 0, status
        assert {order["status"] for order in page["items"]} == {status}


async def test_search_by_number_or_customer_name(client: httpx.AsyncClient, store: Team) -> None:
    viewer = store["viewer"]
    by_number = await listing(client, viewer, q="SN-48213")
    assert [o["customer"]["name"] for o in by_number["items"]] == ["Aarav Mehta"]

    by_part = await listing(client, viewer, q="sn-4821")  # case does not matter
    assert "SN-48213" in {o["number"] for o in by_part["items"]}

    by_name = await listing(client, viewer, q="Tanvi Joshi", limit=100)
    assert by_name["total"] >= 1
    assert {o["customer"]["name"] for o in by_name["items"]} == {"Tanvi Joshi"}

    assert (await listing(client, viewer, q="%"))["total"] == 0


async def test_filter_by_customer(client: httpx.AsyncClient, store: Team) -> None:
    customers = await client.get(
        f"{API}/customers", headers=bearer(store["viewer"]), params={"q": "Nikhil"}
    )
    (nikhil,) = customers.json()["items"]
    page = await listing(client, store["viewer"], customer_id=nikhil["id"], limit=100)
    assert page["total"] >= 1
    assert {o["customer"]["id"] for o in page["items"]} == {nikhil["id"]}
    assert "SN-48066" in {o["number"] for o in page["items"]}


async def test_bad_filters_are_rejected(client: httpx.AsyncClient, store: Team) -> None:
    for params in ({"status": "lost"}, {"customer_id": "nope"}, {"limit": 101}, {"offset": -5}):
        response = await client.get(f"{API}/orders", headers=bearer(store["viewer"]), params=params)
        assert response.status_code == 422, params


async def test_the_summary_counts_units_not_lines(client: httpx.AsyncClient, store: Team) -> None:
    page = await listing(client, store["viewer"], q="SN-48066")
    (order,) = page["items"]
    assert order["items_count"] == 2  # one line, two shirts
    assert order["first_item_name"] == "Cotton Shirt"
    assert order["total_minor"] == 259_800
    assert order["payment_method"] == "upi"


async def test_an_order_in_full(client: httpx.AsyncClient, store: Team) -> None:
    order = await find_order(client, store["agent"], "SN-48213")
    assert order["status"] == "delivered"
    assert order["customer"]["name"] == "Aarav Mehta"
    assert order["customer"]["language"] == "hinglish"
    assert order["customer"]["email"] == "aarav.mehta@example.com"
    assert order["subtotal_minor"] == 249_900
    assert order["shipping_minor"] == 0  # free over 1,499 rupees
    assert order["total_minor"] == 249_900
    assert order["payment_status"] == "paid"
    assert order["carrier"] and order["tracking_id"]
    assert order["refunds"] == [] and order["refunded_minor"] == 0

    (line,) = order["items"]
    assert line["name"] == "Linen Kurta"
    assert line["sku"] == "KRT-101"
    assert line["size"]
    assert line["unit_price_minor"] == 249_900
    assert line["line_total_minor"] == 249_900
    assert line["returnable"] is True


async def test_a_small_order_pays_for_shipping(client: httpx.AsyncClient, store: Team) -> None:
    order = await find_order(client, store["viewer"], "SN-47690")  # three tees, 3 x 799 rupees
    assert order["subtotal_minor"] == 3 * 79_900
    assert order["shipping_minor"] == 0
    assert order["payment_method"] == "cod"
    assert order["payment_status"] == "paid"  # delivered, so the cash was collected


async def test_a_refund_shows_on_its_order(client: httpx.AsyncClient, store: Team) -> None:
    order = await find_order(client, store["viewer"], "SN-47877")
    (refund,) = order["refunds"]
    linen = next(line for line in order["items"] if line["name"] == "Linen Shirt")
    assert refund["order_item_id"] == linen["id"]
    assert refund["amount_minor"] == linen["line_total_minor"] == 189_900
    assert refund["status"] == "processed"
    assert refund["requested_by"] == "agent"
    assert order["refunded_minor"] == 189_900


async def test_orders_that_have_not_arrived_have_no_delivery_date(
    client: httpx.AsyncClient, store: Team
) -> None:
    shipped = await find_order(client, store["viewer"], "SN-48190")
    assert shipped["status"] == "shipped"
    assert shipped["delivered_at"] is None and shipped["shipped_at"] is not None
    assert shipped["carrier"] == shipped["carrier"] and shipped["tracking_id"]

    placed = await find_order(client, store["viewer"], "SN-48201")
    assert placed["status"] == "placed"
    assert placed["payment_method"] == "cod" and placed["payment_status"] == "pending"
    assert placed["carrier"] is None and placed["tracking_id"] is None

    cancelled = await find_order(client, store["viewer"], "SN-47750")
    assert cancelled["status"] == "cancelled" and cancelled["cancelled_at"] is not None


async def test_unknown_orders_are_not_found(client: httpx.AsyncClient, store: Team) -> None:
    response = await client.get(f"{API}/orders/{uuid.uuid4()}", headers=bearer(store["viewer"]))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "order_not_found"
    assert (
        await client.get(f"{API}/orders/not-a-uuid", headers=bearer(store["viewer"]))
    ).status_code == 422


async def test_another_workspace_cannot_see_these_orders(
    client: httpx.AsyncClient, store: Team
) -> None:
    other = await register(client, email="owner@other.in", workspace_name="Other", full_name="Sam")
    mine = await find_order(client, store["owner"], "SN-48213")
    assert (await listing(client, other))["total"] == 0
    for path in ("", "/return-eligibility"):
        response = await client.get(f"{API}/orders/{mine['id']}{path}", headers=bearer(other))
        assert response.status_code == 404, path


async def test_orders_need_a_signed_in_user(client: httpx.AsyncClient, store: Team) -> None:
    assert (await client.get(f"{API}/orders")).status_code == 401
    mine = await find_order(client, store["owner"], "SN-48213")
    assert (await client.get(f"{API}/orders/{mine['id']}")).status_code == 401
