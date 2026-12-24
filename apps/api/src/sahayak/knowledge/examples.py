"""Help articles for the StyleNest example store. Example content only, nothing here is real."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Article:
    title: str
    source: str
    content: str


EXAMPLE_ARTICLES: tuple[Article, ...] = (
    Article(
        "Returns and refunds",
        "Help centre",
        """\
# Returns and refunds

## Return window
You can return an item within 10 days of delivery. The days are counted from the delivery date, \
not the order date. After 10 days we cannot accept the return.

## What can be returned
Items must be unused, unwashed and have their tags. Whole order lines are returned, not part of a \
line. Final-sale items, marked on the product page, cannot be returned. Innerwear and pierced \
jewellery cannot be returned for hygiene reasons.

## How to start a return
Chat with us and share the order number and the email or phone number the order was placed with. \
We check the order against the return policy and tell you straight away whether it can be \
returned and how much will be refunded. Shipping charges are not refunded on a return.

## How the refund works
Refunds go back to the original payment method. Small refunds are processed at once. A larger \
refund is reviewed by a member of our team first, and you get a message in the same chat when it \
is decided. If a refund is rejected we tell you why.
""",
    ),
    Article(
        "Shipping and delivery",
        "Help centre",
        """\
# Shipping and delivery

## Delivery time
Orders are packed within 1 to 2 working days. Delivery takes 3 to 6 working days to metro cities \
and 5 to 8 working days to the rest of India. Remote pin codes can take longer.

## Shipping charges
Shipping is free on orders of Rs 999 or more. Below that it is Rs 79. Cash on delivery adds a \
handling fee of Rs 49.

## Tracking
When your order ships we send the courier name and tracking number by SMS and email. You can also \
ask us in chat with your order number and we will look it up.

## Delayed or lost parcels
If your parcel is more than 3 working days late, tell us in chat and we will take it up with the \
courier. A parcel the courier marks as lost is re-sent or refunded.
""",
    ),
    Article(
        "Payment methods",
        "Help centre",
        """\
# Payment methods

## What we accept
UPI, debit and credit cards, net banking and cash on delivery (COD). Cash on delivery is \
available for orders up to Rs 5,000.

## Payment failed but money was deducted
If the payment failed and the money left your account, the bank reverses it automatically, \
usually within 5 to 7 working days. If it does not come back, share the order number or the \
transaction reference with us in chat.

## Cash on delivery (COD)
Please keep the exact amount ready. A cash on delivery order that is refused at the door may \
limit cash on delivery on your next orders.
""",
    ),
    Article(
        "Size guide",
        "Help centre",
        """\
# Size guide

## Kurtas and shirts
Chest in inches: S 36 to 38, M 38 to 40, L 40 to 42, XL 42 to 44, XXL 44 to 46. Measure around \
the fullest part of your chest and choose the size that matches.

## Between two sizes
If you are between two sizes, take the larger one. Linen and cotton fit a little relaxed, so \
sizing up is rarely needed for these.

## Trousers and skirts
Waist in inches: 28 to 30 is S, 30 to 32 is M, 32 to 34 is L, 34 to 36 is XL. Our trousers have \
a mid rise.

## Wrong size
If the size does not fit, you can exchange it or return it within 10 days of delivery.
""",
    ),
    Article(
        "Fabric care",
        "Help centre",
        """\
# Fabric care

## Linen
Machine wash cold on a gentle cycle, or hand wash. Do not tumble dry. Iron while slightly damp. \
Linen softens and creases naturally, and that is part of how it looks.

## Cotton
Machine wash at 30 degrees with similar colours. Dry in the shade so the colour lasts.

## Denim
Wash inside out in cold water, and not too often. Dry in the shade.

## Dupattas and printed fabrics
Hand wash separately in cold water the first time, because the colour can run. Do not wring or \
soak for long.
""",
    ),
    Article(
        "Exchanges",
        "Help centre",
        """\
# Exchanges

## Size exchange
You can exchange an item for another size within 10 days of delivery, if the size you want is \
in stock. The first size exchange on an order has no charge.

## If your size is out of stock
We will offer a refund instead, under the usual return policy.

## How to ask
Chat with us with the order number and the size you want. A teammate arranges the pickup and the \
new item.
""",
    ),
    Article(
        "Cancellations and address changes",
        "Help centre",
        """\
# Cancellations and address changes

## Cancelling an order
An order can be cancelled until it is shipped. After it ships it cannot be cancelled, but you can \
refuse the delivery or return it once it arrives, under the return policy.

## Changing the delivery address
The address can be changed until the order is shipped. Ask in chat with the order number, and a \
teammate will help. Once the parcel is with the courier the address cannot be changed.
""",
    ),
    Article(
        "Hinglish quick answers",
        "Help centre",
        """\
# Hinglish quick answers

## Return kitne din me ho sakta hai
Delivery ke 10 din ke andar return ho sakta hai. Final sale wale items return nahi hote.

## Refund ya paisa wapas kab milega
Refund original payment method me wapas jaata hai. Chhota refund turant process ho jaata hai, \
bada refund hamari team check karti hai aur aapko isi chat me message milta hai.

## Delivery kitne din me hoti hai
Metro cities me 3 se 6 working din, baaki India me 5 se 8 working din.

## Cash on delivery (COD) hai kya
Haan, Rs 5,000 tak ke orders par cash on delivery hai. Isme Rs 49 handling fee lagti hai.

## Size galat aa gaya
Size badalna ho to 10 din ke andar exchange ya return kar sakte hain.
""",
    ),
)
