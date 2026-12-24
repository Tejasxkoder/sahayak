"""Example data for StyleNest, an invented Indian fashion store.

Nothing here is a real person or order. The names and order numbers match the web console's
example data, so the console and the API tell the same story once they are connected.

Every date is relative to ``now``, so the return window is always interesting: some orders are
inside it, one is a day past it, and one has a single day left. The same ``now`` always
produces the same data.
"""

from __future__ import annotations

import random
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.core.errors import Conflict
from sahayak.models import (
    ActorType,
    Customer,
    Language,
    Order,
    OrderItem,
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
    Product,
    Refund,
    RefundStatus,
)

# sku, name, category, price in rupees, why it cannot be returned (None means it can)
PRODUCTS: list[tuple[str, str, str, int, str | None]] = [
    ("KRT-101", "Linen Kurta", "ethnic-wear", 2499, None),
    ("CRD-201", "Cotton Co-ord Set", "ethnic-wear", 2799, None),
    ("SRE-301", "Block Print Saree", "ethnic-wear", 3299, None),
    ("JKT-401", "Bomber Jacket", "western-wear", 3999, None),
    ("JKT-402", "Denim Jacket", "western-wear", 3499, None),
    ("TRS-501", "Chino Trousers", "western-wear", 1799, None),
    ("SNK-210", "Canvas Sneakers", "footwear", 1999, None),
    ("SHO-601", "Running Shoes", "footwear", 2999, None),
    ("WTC-701", "Analog Watch", "accessories", 2499, None),
    ("BAG-801", "Leather Handbag", "accessories", 4499, None),
    ("BLZ-901", "Slim Fit Blazer", "western-wear", 5999, None),
    ("SHT-111", "Cotton Shirt", "western-wear", 1299, None),
    ("SHT-112", "Formal Shirt", "western-wear", 1599, None),
    ("SHT-113", "Linen Shirt", "western-wear", 1899, None),
    ("KRT-102", "Cotton Kurta", "ethnic-wear", 1499, None),
    ("KRS-121", "Cotton Kurta Set", "ethnic-wear", 2199, None),
    ("KRS-122", "Kurta Set", "ethnic-wear", 2899, None),
    ("DUP-131", "Chanderi Dupatta Set", "ethnic-wear", 3699, None),
    ("DUP-132", "Printed Dupatta", "ethnic-wear", 899, "it is a final-sale item"),
    ("JNS-141", "Straight Jeans", "western-wear", 1999, None),
    ("SKT-151", "Denim Skirt", "western-wear", 1599, None),
    ("TEE-161", "Cotton Tee", "western-wear", 799, None),
]

_SIZES = {
    "ethnic-wear": ["S", "M", "L", "XL"],
    "western-wear": ["S", "M", "L", "XL"],
    "footwear": ["6", "7", "8", "9", "10"],
    "accessories": [None],
}
_BOTTOMS = {"Chino Trousers": ["30", "32", "34"], "Straight Jeans": ["28", "30", "32", "34"]}

# name, city, language. The first fourteen appear in the console's example data.
_NAMED: list[tuple[str, str, Language]] = [
    ("Aarav Mehta", "Pune", Language.hinglish),
    ("Priya Nair", "Gurugram", Language.en),
    ("Rohan Verma", "Lucknow", Language.hi),
    ("Sneha Kulkarni", "Mumbai", Language.en),
    ("Imran Sheikh", "Hyderabad", Language.hinglish),
    ("Meera Iyer", "Chennai", Language.en),
    ("Kabir Anand", "Delhi", Language.hinglish),
    ("Nikhil Bansal", "Jaipur", Language.hinglish),
    ("Ananya Singh", "Bengaluru", Language.en),
    ("Dev Malhotra", "Chandigarh", Language.hinglish),
    ("Divya Rao", "Bengaluru", Language.en),
    ("Harsh Vardhan", "Indore", Language.hi),
    ("Tanvi Joshi", "Nashik", Language.en),
    ("Rhea Kapoor", "Delhi", Language.en),
]
_FIRST = [
    "Aditi", "Arjun", "Bhavna", "Chirag", "Deepa", "Esha", "Farhan", "Gauri", "Himanshu",
    "Isha", "Jatin", "Kavya", "Lakshmi", "Manav", "Neha", "Omkar", "Pooja", "Rahul",
    "Simran", "Tarun",
]  # fmt: skip
_LAST = [
    "Agarwal", "Bhatt", "Chopra", "Desai", "Fernandes", "Gupta", "Hegde", "Khan",
    "Menon", "Pillai", "Reddy", "Saxena", "Trivedi", "Yadav",
]  # fmt: skip
_CITIES = [
    "Mumbai", "Delhi", "Bengaluru", "Pune", "Kolkata", "Ahmedabad", "Surat", "Kochi",
    "Bhopal", "Patna", "Nagpur", "Vadodara",
]  # fmt: skip
_CARRIERS = ["Delhivery", "Blue Dart", "Ecom Express", "India Post"]
_REFUND_REASONS = [
    "wrong_size",
    "damaged_item",
    "not_as_described",
    "changed_mind",
    "late_delivery",
]


@dataclass(frozen=True)
class OrderSpec:
    customer: str
    lines: tuple[tuple[str, int], ...]  # product name, quantity
    status: OrderStatus
    method: PaymentMethod
    # Delivered orders say when they arrived. Others say when they were placed.
    delivered_days_ago: float | None = None
    placed_days_ago: float | None = None
    # (product name, status, reason): a full refund of that line
    refunds: tuple[tuple[str, RefundStatus, str], ...] = ()
    number: str | None = None


# The orders the web console's example data talks about, so they can be followed end to end.
HERO_ORDERS: list[OrderSpec] = [
    OrderSpec(
        "Aarav Mehta",
        (("Linen Kurta", 1),),
        OrderStatus.delivered,
        PaymentMethod.upi,
        delivered_days_ago=4,
        number="SN-48213",
    ),  # wrong size, over the limit
    OrderSpec(
        "Priya Nair",
        (("Cotton Kurta Set", 1),),
        OrderStatus.shipped,
        PaymentMethod.card,
        placed_days_ago=4,
        number="SN-48190",
    ),  # on its way
    OrderSpec(
        "Rohan Verma",
        (("Bomber Jacket", 1),),
        OrderStatus.delivered,
        PaymentMethod.upi,
        delivered_days_ago=3,
        number="SN-48122",
    ),  # arrived damaged
    OrderSpec(
        "Sneha Kulkarni",
        (("Canvas Sneakers", 1),),
        OrderStatus.delivered,
        PaymentMethod.card,
        delivered_days_ago=5,
        number="SN-47980",
    ),  # wants another size
    OrderSpec(
        "Imran Sheikh",
        (("Cotton Shirt", 2),),
        OrderStatus.placed,
        PaymentMethod.cod,
        placed_days_ago=0.1,
        number="SN-48201",
    ),
    OrderSpec(
        "Meera Iyer",
        (("Block Print Saree", 1),),
        OrderStatus.packed,
        PaymentMethod.upi,
        placed_days_ago=1,
        number="SN-48177",
    ),
    OrderSpec(
        "Kabir Anand",
        (("Running Shoes", 1),),
        OrderStatus.delivered,
        PaymentMethod.upi,
        delivered_days_ago=8,
        number="SN-47955",
    ),
    OrderSpec(
        "Divya Rao",
        (("Chanderi Dupatta Set", 1),),
        OrderStatus.delivered,
        PaymentMethod.netbanking,
        delivered_days_ago=9,
        number="SN-47901",
    ),  # one day left in the window
    OrderSpec(
        "Nikhil Bansal",
        (("Cotton Shirt", 2),),
        OrderStatus.delivered,
        PaymentMethod.upi,
        delivered_days_ago=2,
        number="SN-48066",
    ),  # over the limit
    OrderSpec(
        "Ananya Singh",
        (("Printed Dupatta", 1), ("Denim Skirt", 1)),
        OrderStatus.delivered,
        PaymentMethod.card,
        delivered_days_ago=3,
        number="SN-48105",
    ),  # one final-sale line
    OrderSpec(
        "Tanvi Joshi",
        (("Linen Shirt", 1), ("Chino Trousers", 1)),
        OrderStatus.delivered,
        PaymentMethod.upi,
        delivered_days_ago=6,
        number="SN-47877",
        refunds=(("Linen Shirt", RefundStatus.processed, "wrong_size"),),
    ),  # part refunded
    OrderSpec(
        "Harsh Vardhan",
        (("Leather Handbag", 1),),
        OrderStatus.delivered,
        PaymentMethod.card,
        delivered_days_ago=11,
        number="SN-47802",
    ),  # a day past the window
    OrderSpec(
        "Dev Malhotra",
        (("Slim Fit Blazer", 1),),
        OrderStatus.cancelled,
        PaymentMethod.upi,
        placed_days_ago=15,
        number="SN-47750",
    ),
    OrderSpec(
        "Rhea Kapoor",
        (("Cotton Tee", 3),),
        OrderStatus.delivered,
        PaymentMethod.cod,
        delivered_days_ago=20,
        number="SN-47690",
    ),
]

_NEWEST_NUMBER = 48215
_ORDERS_PER_DAY = 21.8


@dataclass(frozen=True, slots=True)
class SeedResult:
    customers: int
    products: int
    orders: int
    refunds: int


@dataclass
class _Plan:
    """Everything to insert, built before anything is written."""

    customers: list[Customer] = field(default_factory=list)
    products: list[Product] = field(default_factory=list)
    orders: list[Order] = field(default_factory=list)
    items: list[OrderItem] = field(default_factory=list)
    refunds: list[Refund] = field(default_factory=list)


def _size_for(product: Product, rng: random.Random) -> str | None:
    if product.name in _BOTTOMS:
        return rng.choice(_BOTTOMS[product.name])
    return rng.choice(_SIZES[product.category])


def _random_specs(rng: random.Random, customers: list[str], used: set[str]) -> list[OrderSpec]:
    names = [name for _sku, name, *_ in PRODUCTS]
    specs: list[OrderSpec] = []
    for _ in range(76):
        roll = rng.random()
        timing: dict[str, float]
        if roll < 0.07:
            status, timing = OrderStatus.placed, {"placed_days_ago": rng.uniform(0.05, 1)}
        elif roll < 0.13:
            status, timing = OrderStatus.packed, {"placed_days_ago": rng.uniform(1, 2)}
        elif roll < 0.25:
            status, timing = OrderStatus.shipped, {"placed_days_ago": rng.uniform(3, 6)}
        elif roll < 0.92:
            status, timing = OrderStatus.delivered, {"delivered_days_ago": rng.uniform(0.2, 35)}
        else:
            status, timing = OrderStatus.cancelled, {"placed_days_ago": rng.uniform(2, 20)}

        chosen = rng.sample(names, rng.choices([1, 2, 3], [6, 3, 1])[0])
        lines = tuple((name, rng.choices([1, 2], [8, 2])[0]) for name in chosen)
        method = rng.choices(
            [PaymentMethod.upi, PaymentMethod.cod, PaymentMethod.card, PaymentMethod.netbanking],
            [5, 3, 3, 1],
        )[0]

        refunds: tuple[tuple[str, RefundStatus, str], ...] = ()
        recent = timing.get("delivered_days_ago", 99) <= 25
        if status is OrderStatus.delivered and recent and rng.random() < 0.12:
            refund_status = rng.choices(
                [RefundStatus.processed, RefundStatus.rejected, RefundStatus.approved,
                 RefundStatus.pending_approval],
                [7, 1, 1, 1],
            )[0]  # fmt: skip
            refunds = ((rng.choice(chosen), refund_status, rng.choice(_REFUND_REASONS)),)

        specs.append(
            OrderSpec(rng.choice(customers), lines, status, method, refunds=refunds, **timing)
        )

    # Numbers rise with time, like a real store's. Newest orders get the highest numbers.
    def age(spec: OrderSpec) -> float:
        return (
            spec.delivered_days_ago + 4
            if spec.delivered_days_ago is not None
            else (spec.placed_days_ago or 0)
        )

    numbered: list[OrderSpec] = []
    for spec in specs:
        number = _NEWEST_NUMBER - round(age(spec) * _ORDERS_PER_DAY)
        while f"SN-{number}" in used:
            number -= 1
        used.add(f"SN-{number}")
        numbered.append(OrderSpec(**{**spec.__dict__, "number": f"SN-{number}"}))
    return numbered


def _build_order(
    spec: OrderSpec,
    *,
    workspace_id: uuid.UUID,
    customer: Customer,
    products: dict[str, Product],
    now: datetime,
    index: int,
    rng: random.Random,
    plan: _Plan,
) -> None:
    day = timedelta(days=1)
    delivered_at = shipped_at = cancelled_at = None
    if spec.delivered_days_ago is not None:
        delivered_at = now - spec.delivered_days_ago * day
        shipped_at = delivered_at - 2 * day
        placed_at = shipped_at - day
    else:
        assert spec.placed_days_ago is not None
        placed_at = now - spec.placed_days_ago * day
        if spec.status is OrderStatus.shipped:
            shipped_at = placed_at + day
        if spec.status is OrderStatus.cancelled:
            cancelled_at = placed_at + timedelta(hours=3)

    order_id = uuid.uuid4()
    subtotal = 0
    for position, (name, quantity) in enumerate(spec.lines):
        product = products[name]
        item = OrderItem(
            id=uuid.uuid4(),
            order_id=order_id,
            product_id=product.id,
            position=position,
            sku=product.sku,
            name=product.name,
            size=_size_for(product, rng),
            quantity=quantity,
            unit_price_minor=product.price_minor,
            returnable=product.returnable,
            non_returnable_reason=product.non_returnable_reason,
        )
        plan.items.append(item)
        subtotal += item.line_total_minor
    shipping = 0 if subtotal >= 149_900 else 9_900

    if spec.status is OrderStatus.cancelled:
        payment_status = (
            PaymentStatus.pending if spec.method is PaymentMethod.cod else PaymentStatus.failed
        )
    elif spec.method is PaymentMethod.cod and spec.status is not OrderStatus.delivered:
        payment_status = PaymentStatus.pending
    else:
        payment_status = PaymentStatus.paid

    shipped = spec.status in (OrderStatus.shipped, OrderStatus.delivered)
    carrier = _CARRIERS[index % len(_CARRIERS)] if shipped else None
    tracking_id = f"{carrier[:3].upper()}{rng.randrange(10**9, 10**10)}" if carrier else None
    plan.orders.append(
        Order(
            id=order_id,
            workspace_id=workspace_id,
            customer_id=customer.id,
            number=spec.number or f"SN-{index}",
            status=spec.status,
            payment_method=spec.method,
            payment_status=payment_status,
            subtotal_minor=subtotal,
            shipping_minor=shipping,
            total_minor=subtotal + shipping,
            placed_at=placed_at,
            shipped_at=shipped_at,
            delivered_at=delivered_at,
            cancelled_at=cancelled_at,
            ship_city=customer.city,
            carrier=carrier,
            tracking_id=tracking_id,
            created_at=placed_at,
        )
    )

    for product_name, status, reason in spec.refunds:
        line = next(i for i in plan.items if i.order_id == order_id and i.name == product_name)
        asked_at = min((delivered_at or now) + day, now)
        decided = status is not RefundStatus.pending_approval
        plan.refunds.append(
            Refund(
                workspace_id=workspace_id,
                order_id=order_id,
                order_item_id=line.id,
                amount_minor=line.line_total_minor,
                reason=reason,
                status=status,
                requested_by=ActorType.agent,
                decided_at=min(asked_at + timedelta(hours=6), now) if decided else None,
                created_at=asked_at,
            )
        )


def build_plan(workspace_id: uuid.UUID, now: datetime) -> _Plan:
    rng = random.Random(2026)
    plan = _Plan()

    for sku, name, category, rupees, reason in PRODUCTS:
        plan.products.append(
            Product(
                id=uuid.uuid4(),
                workspace_id=workspace_id,
                sku=sku,
                name=name,
                category=category,
                price_minor=rupees * 100,
                returnable=reason is None,
                non_returnable_reason=reason,
            )
        )
    products = {p.name: p for p in plan.products}

    people = list(_NAMED)
    named = {name for name, *_ in _NAMED}
    pool = [
        f"{first} {last}" for first in _FIRST for last in _LAST if f"{first} {last}" not in named
    ]
    for name in rng.sample(pool, 26):
        people.append((name, rng.choice(_CITIES), rng.choices(list(Language), [5, 2, 4])[0]))
    for number, (name, city, language) in enumerate(people, start=100):
        plan.customers.append(
            Customer(
                id=uuid.uuid4(),
                workspace_id=workspace_id,
                name=name,
                email=f"{name.lower().replace(' ', '.')}@example.com",
                phone=f"+91 90000 {number:05d}",
                language=language,
                city=city,
                created_at=now - timedelta(days=rng.randint(30, 400)),
            )
        )
    by_name = {c.name: c for c in plan.customers}

    used = {spec.number for spec in HERO_ORDERS if spec.number}
    specs = [*HERO_ORDERS, *_random_specs(rng, [c.name for c in plan.customers], used)]
    for index, spec in enumerate(specs):
        _build_order(
            spec,
            workspace_id=workspace_id,
            customer=by_name[spec.customer],
            products=products,
            now=now,
            index=index,
            rng=rng,
            plan=plan,
        )
    return plan


async def load_stylenest(
    session: AsyncSession, workspace_id: uuid.UUID, *, now: datetime
) -> SeedResult:
    """Add the example store to a workspace that has no store data yet. Does not commit."""
    for model in (Customer, Product, Order):
        if await session.scalar(
            select(model.id).where(model.workspace_id == workspace_id).limit(1)
        ):
            raise Conflict(
                "This workspace already has store data. Example data is only for an empty one.",
                code="already_has_data",
            )

    plan = build_plan(workspace_id, now)
    # One table at a time, parents first, so every foreign key points at a row that exists.
    for batch in (plan.customers, plan.products, plan.orders, plan.items, plan.refunds):
        session.add_all(batch)
        await session.flush()
    return SeedResult(
        customers=len(plan.customers),
        products=len(plan.products),
        orders=len(plan.orders),
        refunds=len(plan.refunds),
    )
