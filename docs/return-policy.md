# Return policy

The rules live in one function, `evaluate_return` in `apps/api/src/sahayak/domain/returns.py`. It has no database, no model and no clock inside it, so the same answer comes out whether the question comes from the console, the AI agent or an evaluation case.

**The agent does not decide, it asks.** It calls the policy through a tool and relays the result. A customer who argues, pleads or claims a manager said yes cannot change the outcome, because the outcome is not produced by the language model.

## The rules

An order is checked first, then each line the customer wants to return.

| Check | Level | Fails with | Rule |
| --- | --- | --- | --- |
| Not cancelled | order | `order_cancelled` | A cancelled order has nothing to return. |
| Delivered | order | `not_delivered` | Returns start after delivery. Before that, the order is cancelled, not returned. |
| Inside the window | order | `window_expired` | The window is `return_window_days` (a workspace setting, 0 to 90, default 10) counted from the delivery time. The last moment is delivery plus that many days, and it is allowed. |
| Paid | order | `payment_not_received` | Cash on delivery counts as paid once delivered and collected. |
| Returnable | line | `item_not_returnable` | Final-sale items. The rule is copied onto the order line when the order is placed, so changing a product later does not affect orders already bought. |
| Not already refunded | line | `already_refunded` | Refunds that are pending, approved or processed count. A rejected refund does not. |
| In this order | request | `item_not_in_order` | Asking about a line that is not part of the order makes the whole request ineligible. |

## How much

- Whole lines only. The amount for a line is quantity times unit price, minus any refund on that line that still counts.
- Shipping is never refunded on a customer return.
- Several lines can be returned at once. The decision lists each line with its own reasons, and the total is the sum of the eligible ones.

## Who approves

If the refundable total is **above** the workspace's `auto_approve_limit_minor`, the decision has `approval_required: true` and a person must approve it. A total **equal** to the limit is approved without a person. Money is in minor units, so 200000 is 2,000 rupees.

The policy answers for the request in front of it. The refund service adds one rule on top: money already refunded or waiting on the same order counts toward the limit, so asking for lines one at a time does not get under it. See [Refunds and approvals](api.md#refunds-and-approvals).

## Reading a decision

```json
{
  "eligible": true,
  "refundable_minor": 249900,
  "approval_required": true,
  "auto_approve_limit_minor": 200000,
  "window_ends_at": "2026-12-20T10:15:00Z",
  "days_left": 6,
  "findings": [],
  "lines": [{ "name": "Linen Kurta", "eligible": true, "refundable_minor": 249900, "findings": [] }]
}
```

`findings` lists every reason, each with a `code` to branch on and a `message` that is safe to read to a customer. An eligible decision has none.
