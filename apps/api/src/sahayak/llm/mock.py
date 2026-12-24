"""A scripted stand-in for a real model: deterministic, free, and good enough to run the whole
agent loop. It powers the tests, the CI runs and a demo with no API key
(``SAHAYAK_LLM_PROVIDERS=mock``).

It is not smart. It reads the customer's message for an order number, a few intent words and
contact details, asks for a tool the way a model would, then turns the tool's JSON into a
short reply in English, Hindi or Hinglish.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Any

from sahayak.core.language import detect_language
from sahayak.llm.types import (
    ChatMessage,
    Completion,
    GenerationOptions,
    StreamItem,
    TextDelta,
    ToolCall,
    ToolSpec,
    Usage,
)

ORDER_RE = re.compile(r"\bSN-\d{3,6}\b", re.IGNORECASE)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?\d{5}[\s-]?\d{5}(?!\d)")

RETURN_WORDS = (
    "return", "refund", "wapas", "vapas", "paisa", "paise", "exchange", "लौटा", "वापस", "रिफंड",
)  # fmt: skip
KNOWLEDGE_WORDS = (
    "policy", "shipping", "delivery charge", "delivery time", "cod", "cash on delivery",
    "payment method",
    "upi", "size guide", "sizing", "which size", "how long", "wash", "fabric", "care", "kitne din",
    "kitna time", "kab tak", "charges", "exchange", "cancel", "address change", "नीति", "शिपिंग",
)  # fmt: skip
HUMAN_WORDS = (
    "human", "insaan", "insan", "manager", "complaint", "shikayat", "real person", "इंसान", "शिकायत",
)  # fmt: skip

CONFIRM_WORDS = {
    "yes", "y", "yep", "yeah", "confirm", "confirmed", "ok", "okay", "sure", "haan", "han", "ha",
    "haa", "हाँ", "हां", "जी", "ठीक",
}  # fmt: skip

TEXT: dict[str, dict[str, str]] = {
    "en": {
        "greet": "Hi! I can check an order, tell you if it can be returned, or connect you "
        "with a teammate. What do you need?",
        "ask_order": "Sure. What is your order number? It looks like SN-12345.",
        "ask_contact": "To protect your order I need the email or phone number it was "
        "placed with. Could you share it?",
        "not_found": "I could not find that order for you. Please check the number and the "
        "email or phone you used.",
        "order": "Order {number} is {status}. Total {total}. Items: {items}.{tracking}",
        "eligible": "Order {number} can be returned. Refundable amount {amount}, "
        "{days} day(s) left in the window.",
        "needs_approval": " A teammate has to approve this refund first.",
        "confirm": " Reply yes and I will request the refund.",
        "refund_done": "Done. Your refund of {amount} for order {number} has been issued.",
        "refund_pending": "I have sent your refund of {amount} for order {number} to a teammate "
        "for approval. You will get a message here once it is decided.",
        "not_eligible": "Order {number} cannot be returned: {reasons}",
        "handoff": "I have asked a teammate to take over. They will reply here soon.",
        "error": "Sorry, something went wrong on my side. Could you try again?",
        "kb_none": "I could not find that in our help articles, and I do not want to guess. "
        "Shall I connect you with a teammate?",
        "help": "I can help with order status and returns. Share your order number to start.",
    },
    "hinglish": {
        "greet": "Namaste! Main order check kar sakta hoon, return ho sakta hai ya nahi bata "
        "sakta hoon, ya aapko teammate se mila sakta hoon. Kya chahiye?",
        "ask_order": "Zaroor. Aapka order number kya hai? Aisa dikhta hai: SN-12345.",
        "ask_contact": "Order ki suraksha ke liye mujhe wo email ya phone number chahiye jisse "
        "order kiya tha. Share karenge?",
        "not_found": "Mujhe ye order nahi mila. Number aur email/phone dobara check kar lijiye.",
        "order": "Order {number} {status} hai. Total {total}. Items: {items}.{tracking}",
        "eligible": "Order {number} return ho sakta hai. Refund amount {amount}, window me "
        "{days} din bache hain.",
        "needs_approval": " Is refund ko pehle ek teammate approve karega.",
        "confirm": " Refund ke liye 'haan' likhiye.",
        "refund_done": "Ho gaya. Order {number} ka {amount} ka refund issue kar diya gaya hai.",
        "refund_pending": "Maine order {number} ka {amount} ka refund approval ke liye teammate "
        "ko bhej diya hai. Faisla hote hi yahin message aayega.",
        "not_eligible": "Order {number} return nahi ho sakta: {reasons}",
        "handoff": "Maine ek teammate ko bula liya hai. Wo jaldi yahin reply karenge.",
        "error": "Maaf kijiye, mujhse kuch gadbad ho gayi. Dobara try karenge?",
        "kb_none": "Ye hamare help articles me nahi mila, aur guess karna theek nahi hoga. "
        "Kya teammate se connect kar doon?",
        "help": "Main order status aur return me madad kar sakta hoon. Shuru karne ke liye "
        "order number bhejiye.",
    },
    "hi": {
        "greet": "नमस्ते! मैं ऑर्डर देख सकता हूँ, बता सकता हूँ कि वापसी हो सकती है या नहीं, या "
        "आपको टीम के किसी साथी से जोड़ सकता हूँ। बताइए क्या चाहिए?",
        "ask_order": "ज़रूर। आपका ऑर्डर नंबर क्या है? जैसे SN-12345।",
        "ask_contact": "ऑर्डर की सुरक्षा के लिए मुझे वही ईमेल या फ़ोन नंबर चाहिए जिससे ऑर्डर किया था।",
        "not_found": "मुझे यह ऑर्डर नहीं मिला। कृपया नंबर और ईमेल/फ़ोन दोबारा जाँच लें।",
        "order": "ऑर्डर {number} की स्थिति: {status}। कुल {total}। सामान: {items}।{tracking}",
        "eligible": "ऑर्डर {number} वापस हो सकता है। रिफंड राशि {amount}, अवधि में {days} दिन बचे हैं।",
        "needs_approval": " इस रिफंड को पहले टीम का कोई साथी मंज़ूर करेगा।",
        "confirm": " रिफंड के लिए 'हाँ' लिखें।",
        "refund_done": "हो गया। ऑर्डर {number} का {amount} का रिफंड जारी कर दिया गया है।",
        "refund_pending": "मैंने ऑर्डर {number} का {amount} का रिफंड मंज़ूरी के लिए टीम के साथी को "
        "भेज दिया है। फ़ैसला होते ही यहीं संदेश मिलेगा।",
        "not_eligible": "ऑर्डर {number} वापस नहीं हो सकता: {reasons}",
        "handoff": "मैंने टीम के एक साथी को बुला लिया है। वे जल्द ही यहीं जवाब देंगे।",
        "error": "माफ़ कीजिए, कुछ गड़बड़ हो गई। क्या आप दोबारा कोशिश करेंगे?",
        "kb_none": "यह हमारे हेल्प आर्टिकल में नहीं मिला, और अंदाज़ा लगाना ठीक नहीं होगा। "
        "क्या मैं टीम के किसी साथी से जोड़ दूँ?",
        "help": "मैं ऑर्डर की स्थिति और वापसी में मदद कर सकता हूँ। शुरू करने के लिए ऑर्डर नंबर भेजें।",
    },
}


def _lead(passage: str, limit: int = 260) -> str:
    """The start of a passage, cut at the end of a sentence."""
    flat = " ".join(passage.split())
    if len(flat) <= limit:
        return flat
    cut = flat[:limit]
    end = max(cut.rfind(". "), cut.rfind("। "))
    return cut[: end + 1] if end > 60 else cut.rstrip() + "..."


def _has(text: str, words: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(word in lowered for word in words)


class MockProvider:
    name = "mock"
    model = "mock-1"

    async def stream(
        self,
        messages: list[ChatMessage],
        tools: list[ToolSpec] | None = None,
        options: GenerationOptions | None = None,
    ) -> AsyncIterator[StreamItem]:
        available = {t.name for t in tools or []}
        text, calls = self._respond(messages, available)
        words = text.split(" ")
        for position, word in enumerate(words):
            if text:
                yield TextDelta(word + (" " if position < len(words) - 1 else ""))
        yield Completion(
            text=text,
            tool_calls=tuple(calls),
            usage=Usage(prompt_tokens=sum(len(m.content or "") for m in messages) // 4,
                        completion_tokens=len(words)),
            provider=self.name,
            model=self.model,
            finish_reason="tool_calls" if calls else "stop",
            latency_ms=1,
        )  # fmt: skip

    # ---- the script -------------------------------------------------------------------------

    def _respond(
        self, messages: list[ChatMessage], available: set[str]
    ) -> tuple[str, list[ToolCall]]:
        users = [m.content or "" for m in messages if m.role == "user"]
        last = messages[-1] if messages else None
        language = detect_language(users[-1]) if users else "en"
        say = TEXT[language]

        if last is not None and last.role == "tool":
            return self._after_tool(last, say), []

        text = users[-1] if users else ""
        order_number = self._latest_order_number(users)
        contact = self._contact(users)
        wants_human = _has(text, HUMAN_WORDS)
        mentions_order = bool(ORDER_RE.search(text))
        gave_contact_now = bool(EMAIL_RE.search(text) or PHONE_RE.search(text))

        if wants_human and "handoff_to_human" in available:
            return "", [self._call(messages, "handoff_to_human", {"reason": text[:200]})]

        confirmed = self._confirmed_refund(messages, text, contact)
        if confirmed is not None and "request_refund" in available:
            return "", [self._call(messages, "request_refund", confirmed)]

        if order_number and (mentions_order or gave_contact_now):
            intent_text = next((u for u in reversed(users) if ORDER_RE.search(u)), text)
            wants_return = _has(intent_text, RETURN_WORDS)
            tool = "check_return_policy" if wants_return else "get_order"
            if tool in available:
                args: dict[str, Any] = {"order_number": order_number.upper()}
                if contact:
                    args["contact"] = contact
                return "", [self._call(messages, tool, args)]

        if "search_knowledge_base" in available and _has(text, KNOWLEDGE_WORDS):
            return "", [self._call(messages, "search_knowledge_base", {"query": text[:200]})]

        if _has(text, RETURN_WORDS) or _has(text, ("order", "ऑर्डर", "track", "kahan", "kab")):
            return say["ask_order"], []
        if _has(text, ("hi", "hello", "hey", "namaste", "namaskar", "नमस्ते")):
            return say["greet"], []
        return say["help"], []

    @staticmethod
    def _confirmed_refund(
        messages: list[ChatMessage], text: str, contact: str | None
    ) -> dict[str, Any] | None:
        """The arguments for request_refund, if the customer just said yes to an eligible check."""
        tokens = re.findall(r"\w+", text.lower())
        if not tokens or len(tokens) > 6 or not set(tokens) & CONFIRM_WORDS:
            return None
        for message in reversed(messages):
            if message.role != "tool":
                continue
            if message.name == "request_refund":
                return None  # already asked for it after the last check
            if message.name != "check_return_policy":
                continue
            try:
                data = json.loads(message.content or "{}")
            except ValueError:
                return None
            lines = [line["line"] for line in data.get("lines", []) if line.get("eligible")]
            if not data.get("eligible") or not lines:
                return None
            arguments: dict[str, Any] = {
                "order_number": data["order_number"],
                "lines": lines,
                "reason": "customer asked for a refund",
            }
            if contact:
                arguments["contact"] = contact
            return arguments
        return None

    @staticmethod
    def _latest_order_number(users: list[str]) -> str | None:
        for text in reversed(users):
            found = ORDER_RE.search(text)
            if found:
                return found.group(0)
        return None

    @staticmethod
    def _contact(users: list[str]) -> str | None:
        for text in reversed(users):
            email = EMAIL_RE.search(text)
            if email:
                return email.group(0)
            phone = PHONE_RE.search(text)
            if phone:
                return phone.group(0)
        return None

    @staticmethod
    def _call(messages: list[ChatMessage], name: str, arguments: dict[str, Any]) -> ToolCall:
        earlier = sum(1 for m in messages if m.role == "tool")
        return ToolCall(id=f"call_mock_{earlier + 1}", name=name, arguments=arguments)

    @staticmethod
    def _after_tool(message: ChatMessage, say: dict[str, str]) -> str:
        try:
            data = json.loads(message.content or "{}")
        except ValueError:
            return say["error"]
        if not isinstance(data, dict) or "error" in data:
            return say["error"]
        if message.name == "search_knowledge_base":
            if not data.get("found"):
                return say["kb_none"]
            top = data["passages"][0]
            return f"{_lead(top['text'])} [{top['n']}]"
        if message.name == "handoff_to_human":
            return say["handoff"]
        if not data.get("found"):
            return say["ask_contact"] if data.get("needs_contact") else say["not_found"]
        if message.name == "get_order":
            order = data["order"]
            items = ", ".join(f"{i['name']} x{i['quantity']}" for i in order["items"])
            tracking = order.get("tracking")
            tail = f" {tracking['carrier']} {tracking['tracking_id']}." if tracking else ""
            return say["order"].format(
                number=order["number"],
                status=order["status"],
                total=order["total"],
                items=items,
                tracking=tail,
            )
        if message.name == "request_refund":
            key = "refund_pending" if data["status"] == "pending_approval" else "refund_done"
            return say[key].format(number=data["order_number"], amount=data["amount"])
        if message.name == "check_return_policy":
            if data["eligible"]:
                text = say["eligible"].format(
                    number=data["order_number"], amount=data["refundable"], days=data["days_left"]
                )
                text += say["needs_approval"] if data["approval_required"] else ""
                return text + say["confirm"]
            reasons = " ".join(data.get("reasons") or [])
            return say["not_eligible"].format(number=data["order_number"], reasons=reasons)
        return say["error"]
