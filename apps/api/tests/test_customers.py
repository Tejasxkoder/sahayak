import uuid
from typing import Any

import httpx
import pytest

from sahayak.services.customers import escape_like
from support import API, bearer, register

Team = dict[str, dict[str, Any]]


async def listing(
    client: httpx.AsyncClient, caller: dict[str, Any], **params: Any
) -> dict[str, Any]:
    response = await client.get(f"{API}/customers", headers=bearer(caller), params=params)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(
    ("text", "escaped"),
    [("plain", "plain"), ("50%", "50\\%"), ("a_b", "a\\_b"), ("back\\slash", "back\\\\slash")],
)
def test_search_text_cannot_act_as_a_wildcard(text: str, escaped: str) -> None:
    assert escape_like(text) == escaped


async def test_customers_are_listed_a_to_z(client: httpx.AsyncClient, store: Team) -> None:
    page = await listing(client, store["viewer"], limit=100)
    names = [customer["name"] for customer in page["items"]]
    assert page["total"] == len(names) >= 40
    assert names == sorted(names, key=str.lower)
    assert "Aarav Mehta" in names


async def test_paging_walks_through_everyone_once(client: httpx.AsyncClient, store: Team) -> None:
    seen: list[str] = []
    offset = 0
    while True:
        page = await listing(client, store["agent"], limit=15, offset=offset)
        seen += [customer["id"] for customer in page["items"]]
        offset += 15
        if offset >= page["total"]:
            break
    assert len(seen) == len(set(seen)) == page["total"]


async def test_search_matches_name_email_and_phone(client: httpx.AsyncClient, store: Team) -> None:
    viewer = store["viewer"]
    by_name = await listing(client, viewer, q="aarav")
    assert [c["name"] for c in by_name["items"]] == ["Aarav Mehta"]

    by_email = await listing(client, viewer, q="priya.nair@")
    assert [c["name"] for c in by_email["items"]] == ["Priya Nair"]

    phone = by_name["items"][0]["phone"]
    by_phone = await listing(client, viewer, q=phone)
    assert [c["name"] for c in by_phone["items"]] == ["Aarav Mehta"]

    assert (await listing(client, viewer, q="nobody-has-this-name"))["total"] == 0


async def test_a_percent_sign_in_the_search_box_is_just_a_percent_sign(
    client: httpx.AsyncClient, store: Team
) -> None:
    assert (await listing(client, store["viewer"], q="%"))["total"] == 0
    assert (await listing(client, store["viewer"], q="_"))["total"] == 0


async def test_filter_by_language(client: httpx.AsyncClient, store: Team) -> None:
    everyone = (await listing(client, store["viewer"], limit=100))["items"]
    for language in ("en", "hi", "hinglish"):
        page = await listing(client, store["viewer"], language=language, limit=100)
        expected = [c for c in everyone if c["language"] == language]
        assert page["total"] == len(expected) > 0
        assert {c["language"] for c in page["items"]} == {language}


async def test_unknown_language_and_big_pages_are_rejected(
    client: httpx.AsyncClient, store: Team
) -> None:
    for params in ({"language": "klingon"}, {"limit": 101}, {"limit": 0}, {"offset": -1}):
        response = await client.get(
            f"{API}/customers", headers=bearer(store["viewer"]), params=params
        )
        assert response.status_code == 422, params


async def test_a_customer_with_orders_shows_their_totals_and_latest_orders(
    client: httpx.AsyncClient, store: Team
) -> None:
    owner = store["owner"]
    (dev,) = (await listing(client, owner, q="Dev Malhotra"))["items"]
    orders = await client.get(
        f"{API}/orders", headers=bearer(owner), params={"customer_id": dev["id"], "limit": 100}
    )
    mine = orders.json()["items"]
    cancelled = [o for o in mine if o["status"] == "cancelled"]
    kept = [o for o in mine if o["status"] != "cancelled"]
    assert cancelled, "Dev's blazer order was cancelled"

    # A cancelled order is not a sale, so it is in neither number.
    assert dev["orders_count"] == len(kept)
    assert dev["lifetime_value_minor"] == sum(o["total_minor"] for o in kept)

    detail = await client.get(f"{API}/customers/{dev['id']}", headers=bearer(owner))
    assert detail.status_code == 200
    body = detail.json()
    assert body["orders_count"] == dev["orders_count"]
    placed = [o["placed_at"] for o in body["recent_orders"]]
    assert placed == sorted(placed, reverse=True)
    assert {o["customer"]["name"] for o in body["recent_orders"]} == {"Dev Malhotra"}
    assert len(body["recent_orders"]) <= 10


async def test_a_customer_with_no_orders_has_zero_totals(
    client: httpx.AsyncClient, store: Team
) -> None:
    everyone = (await listing(client, store["owner"], limit=100))["items"]
    quiet = [c for c in everyone if c["orders_count"] == 0]
    for customer in quiet[:1]:
        detail = await client.get(
            f"{API}/customers/{customer['id']}", headers=bearer(store["owner"])
        )
        assert detail.json()["lifetime_value_minor"] == 0
        assert detail.json()["recent_orders"] == []


async def test_unknown_customers_are_not_found(client: httpx.AsyncClient, store: Team) -> None:
    response = await client.get(f"{API}/customers/{uuid.uuid4()}", headers=bearer(store["viewer"]))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "customer_not_found"


async def test_another_workspace_cannot_see_these_customers(
    client: httpx.AsyncClient, store: Team
) -> None:
    other = await register(client, email="owner@other.in", workspace_name="Other", full_name="Sam")
    assert (await listing(client, other))["total"] == 0
    (aarav,) = (await listing(client, store["owner"], q="Aarav"))["items"]
    response = await client.get(f"{API}/customers/{aarav['id']}", headers=bearer(other))
    assert response.status_code == 404


async def test_customers_need_a_signed_in_user(client: httpx.AsyncClient) -> None:
    assert (await client.get(f"{API}/customers")).status_code == 401
