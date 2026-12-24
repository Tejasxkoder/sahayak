# API reference

Base URL in development: `http://localhost:8000`. Interactive docs, generated from the code, are at `/docs` (Swagger) and `/openapi.json`. This page explains the parts the generated docs cannot: how sign-in works, who may do what, and why.

## Sign in

```bash
# Create a workspace and its owner account
curl -X POST localhost:8000/api/v1/auth/register -H 'content-type: application/json' -d '{
  "workspace_name": "StyleNest", "full_name": "Riya Sharma",
  "email": "riya@stylenest.in", "password": "a long enough password"
}'

# Use the access token on every other call
curl localhost:8000/api/v1/me -H "Authorization: Bearer $ACCESS_TOKEN"
```

Every sign-in returns a pair of tokens:

| Token | Lives | What it is |
| --- | --- | --- |
| `access_token` | 15 minutes | A signed JWT. Sent as a bearer token. |
| `refresh_token` | 14 days | A random string. Traded for a new pair at `POST /auth/refresh`. |

Both lifetimes are settings (`SAHAYAK_ACCESS_TOKEN_MINUTES`, `SAHAYAK_REFRESH_TOKEN_DAYS`).

### How refresh tokens behave

- **They work once.** Each refresh returns a new refresh token and retires the old one.
- **Replaying a retired token ends the session.** If a token that was already used shows up again, it was copied. Every token from that sign-in is revoked, so the thief and the owner both have to sign in again. Other devices are not affected.
- **They are stored hashed** (SHA-256). A copy of the database cannot be used to sign in.
- **Changing the password signs out every device.** Removing someone from a workspace ends their sign-ins to it.

### Why the role in the token is ignored

The access token carries the user's role so a client can show or hide buttons. The server never trusts it. Each request reads the membership from the database, so a demoted or removed member loses access on their next request, not 15 minutes later. It costs one indexed query per request.

## Roles

Each role includes everything below it.

| Role | Can |
| --- | --- |
| `viewer` | Read the workspace, the team, customers, orders and conversations, and ask the return policy about an order |
| `agent` | Start conversations and talk to the support agent. Approve or reject refunds that wait for a person |
| `admin` | Change workspace settings. Read the audit log. Add, change and remove **agents and viewers** |
| `owner` | Everything, including managing admins and other owners and loading the example store |

Rules that hold however the API is called:

- An admin cannot hand out, change or remove the `admin` or `owner` role.
- A workspace always keeps at least one owner. Demoting or removing the last one fails with `409 last_owner`.
- Member ids belong to one workspace. An id from another workspace answers `404`, the same as an id that does not exist.

## Endpoints

All under `/api/v1`. Roles are the minimum needed.

| Method and path | Role | Purpose |
| --- | --- | --- |
| `POST /auth/register` | none | Create a workspace and its owner |
| `POST /auth/login` | none | Sign in. Send `workspace_slug` if the email is in several workspaces |
| `POST /auth/refresh` | none | Trade a refresh token for a new pair |
| `POST /auth/logout` | none | End this sign-in (`204`, safe to repeat) |
| `POST /auth/password` | any | Change password and sign out everywhere (`204`) |
| `GET /me` | viewer | The signed-in user, workspace and role |
| `GET /workspace` | viewer | Workspace and its policy limits |
| `PATCH /workspace` | admin | Change `name`, `timezone`, `auto_approve_limit_minor`, `return_window_days` |
| `GET /team` | viewer | Everyone in the workspace |
| `POST /team` | admin | Add a member (see below) |
| `PATCH /team/{id}` | admin | Change a member's role |
| `DELETE /team/{id}` | admin | Remove a member (`204`) |
| `POST /workspace/demo-data` | owner | Load the StyleNest example store into an empty workspace (`201`) |
| `GET /customers` | viewer | Customers A to Z. Filters: `q` (name, email or phone), `language` |
| `GET /customers/{id}` | viewer | One customer, their totals and their ten latest orders |
| `GET /orders` | viewer | Orders, newest first. Filters: `status`, `customer_id`, `q` (number or customer name) |
| `GET /orders/{id}` | viewer | One order with its lines, delivery details and refunds |
| `GET /orders/{id}/return-eligibility` | viewer | Can this order, or some lines of it, be returned? |
| `POST /conversations` | agent | Start a conversation, optionally for a known customer (`201`) |
| `GET /conversations` | viewer | Conversations, most recently active first. Filters: `status`, `customer_id` |
| `GET /conversations/{id}` | viewer | One conversation with every message, tool call and tool result |
| `POST /conversations/{id}/messages` | agent | Say something and get the agent's whole answer |
| `POST /conversations/{id}/messages/stream` | agent | The same, as server-sent events while the answer is written |
| `GET /knowledge/documents` | viewer | Help articles, A to Z, with how many passages each has |
| `POST /knowledge/documents` | admin | Add an article (`title`, `content`, optional `source`). It is cut into passages and embedded |
| `GET /knowledge/documents/{id}` | viewer | One article with its text and its passages |
| `PATCH /knowledge/documents/{id}` | admin | Change title, text or source. New text is embedded again |
| `DELETE /knowledge/documents/{id}` | admin | Delete an article and its passages |
| `POST /knowledge/search` | viewer | The passages that answer a question, with scores |
| `POST /knowledge/reindex` | admin | Embed again every passage made by a different embedder |
| `POST /knowledge/examples` | admin | Add the StyleNest example help articles that are not there yet |
| `GET /refunds` | viewer | Refunds, newest first. Filters: `status`, `order_id` |
| `GET /refunds/{id}` | viewer | One refund with its order, customer, decision and the conversation it came from |
| `POST /refunds/{id}/approve` | agent | Approve a refund that is waiting. Optional body `{"note": "..."}` |
| `POST /refunds/{id}/reject` | agent | Reject it. Optional `note`, which the customer is shown |
| `GET /llm/status` | admin | The AI providers in the order they are tried, and which are cooling down |
| `POST /llm/check` | admin | Ask each provider a tiny question to see whether its key and model work |
| `GET /audit` | admin | Who did what, newest first. Filters: `action`, `actor_type`, `target_type`, `target_id` |

Outside `/api/v1`: `GET /healthz` (is the process up) and `GET /readyz` (can it reach the database, `503` if not).

**Adding a member.** There is no email invite yet. If the person already has an account they are simply added. If not, `full_name` and `password` are required: the admin sets a first password and the person changes it at `POST /auth/password`.

### Lists

Every list takes `limit` (1 to 100, default 25) and `offset`, and answers `{"items": [...], "total": 90, "limit": 25, "offset": 0}`. `total` counts everything that matches the filters, not just the page. Searches treat `%` and `_` as ordinary characters.

### Customers and orders

An order's lines keep a copy of the product's name, price and return rules as they were when it was placed, so changing a product later never rewrites an old order. A customer's `orders_count` and `lifetime_value_minor` leave out cancelled orders, which were never sales.

Refunds are per order line. A refund counts against its line unless it was rejected, because a rejected one never moved any money.

### Return eligibility

```bash
curl "localhost:8000/api/v1/orders/$ORDER_ID/return-eligibility" -H "Authorization: Bearer $ACCESS_TOKEN"
# a single line, or several: add ?item_id=<line id>&item_id=<line id>
```

```json
{
  "order_number": "SN-48213",
  "eligible": true,
  "refundable_minor": 249900,
  "approval_required": true,
  "auto_approve_limit_minor": 200000,
  "return_window_days": 10,
  "window_ends_at": "2026-12-20T10:00:00Z",
  "days_left": 6,
  "findings": [],
  "lines": [{ "name": "Linen Kurta", "eligible": true, "refundable_minor": 249900, "findings": [] }]
}
```

Asking changes nothing: it does not start a refund. The answer comes from the policy in [return-policy.md](return-policy.md) using the workspace's own window and limit, and the same input always gives the same answer. When something is not allowed, `findings` lists each reason with a stable `code` to branch on (`window_expired`, `not_delivered`, `order_cancelled`, `payment_not_received`, `item_not_returnable`, `already_refunded`, `item_not_in_order`) and a `message` that is safe to read to a customer.

### The audit log

Changes to the workspace, its team and passwords, and loading the example store, are written to the audit log in the same transaction as the change itself. A change never goes without its record, and a change that fails leaves none. A change that does not change anything (a role set to the role it already has) writes nothing. The log stores the actor's name as text, so it still reads correctly after that person is removed. Passwords and tokens never appear in it.

### Conversations and the agent

A conversation is a list of messages. A **turn** is one customer message and everything that follows from it: the model's replies, the tools it called, what they returned, and the final answer. `POST .../messages` runs a turn and returns it:

```json
{
  "user_message": { "position": 0, "role": "user", "content": "return SN-48213, my email is aarav.mehta@example.com" },
  "messages": [
    { "position": 1, "role": "assistant", "tool_calls": [{ "id": "call_1", "name": "check_return_policy", "arguments": { "order_number": "SN-48213", "contact": "aarav.mehta@example.com" } }] },
    { "position": 2, "role": "tool", "tool_name": "check_return_policy", "tool_call_id": "call_1", "content": "{\"eligible\": true, ...}" },
    { "position": 3, "role": "assistant", "content": "Order SN-48213 can be returned. Refundable amount ₹2,499, 6 day(s) left in the window. A teammate has to approve this refund first.", "provider": "groq", "model": "llama-3.3-70b-versatile", "prompt_tokens": 812, "completion_tokens": 41 }
  ],
  "status": "open"
}
```

- **Who is asking.** A conversation started with a `customer_id` is that customer's. Without one, the agent shows an order only to someone who gives the email or phone number it was placed with. This is checked in code, not in the prompt. A wrong email looks exactly like an order that does not exist, so the endpoint cannot be used to find out which order numbers are real.
- **Handing over.** When a customer asks for a person, or the agent cannot finish, the conversation's `status` becomes `needs_human`, `handoff_reason` says why, and an audit event `conversation.handoff` is written. A model that keeps asking for tools is stopped after `SAHAYAK_AGENT_MAX_STEPS` (6) model calls and hands over the same way.
- **One turn is one transaction.** The customer's message, every step and the audit record are saved together at the end. If every AI provider fails, the call answers `503` and nothing was saved, so sending the same message again is safe.
- **Memory.** The model sees the last 40 messages of the conversation, starting at a customer message so a tool result is never cut from its call.
- **Provider details.** Each model message records which provider and model wrote it and its token counts, so cost can be shown later. A provider's private extras are kept in the database and never returned.

**Streaming.** `POST .../messages/stream` takes the same body and answers `text/event-stream`:

| Event | Data | Meaning |
| --- | --- | --- |
| `user_message` | `{id, position}` | The customer's message was accepted |
| `token` | `{text}` | A piece of the answer. Join them in order |
| `reset` | `{provider}` | That provider failed mid-answer. Throw away the text so far, the next provider starts over |
| `tool_call` | `{id, name, arguments}` | The agent is calling a tool |
| `tool_result` | `{id, name, ok}` | The tool finished. What it returned is in `done` |
| `done` | the same body as the non-streaming call | The turn is saved. Last event |
| `error` | `{code, message}` | The turn failed and nothing was saved. Last event |

A missing conversation or a bad message is a normal `404` or `422` before the stream starts. After it starts, failures arrive as an `error` event, because the status line has already been sent. If the client closes the connection before `done`, the turn is cancelled and nothing is saved.

The conversation endpoints take a staff token. The customer-facing widget uses API keys through the public API.

**A person joins in.** A teammate (agent role or above) can step into a chat:

| Call | Body | What it does |
| --- | --- | --- |
| `POST /conversations/{id}/reply` | `{"text": "..."}` | Saves the reply as the teammate and takes the conversation over. It is stored as an `assistant` message with `provider: "staff"` and `model` set to the teammate's name, so the shopper sees it like any other reply |
| `POST /conversations/{id}/state` | `{"action": "take_over" \| "resolve" \| "hand_back"}` | `take_over` sets `handled_by` and the status `needs_human`. `resolve` sets `resolved_at`. `hand_back` clears `handled_by` and sets the status back to `open`, so the agent answers again |

While `handled_by` is set the agent stays quiet: the shopper's messages are saved and nothing else happens. A new shopper message clears `resolved_at`. The conversation body carries `handled_by` and `resolved_at`. Audit events: `conversation.staff_reply`, `conversation.taken_over`, `conversation.resolved`, `conversation.handed_back`. The chat widget asks for new replies every six seconds while its chat is open and waiting for a person, so a teammate's answer shows up without the shopper reloading.

### AI providers

The agent talks to the model through an ordered list of free-tier providers: OpenRouter, then Groq, then Google (the Gemini API). The first one that works answers. A provider that is rate limited, out of free requests, down or has a bad key is skipped for a while, and the next one is tried. How long depends on the failure: a rate limit follows the provider's `Retry-After`, an outage waits 60 seconds, and a bad key waits 10 minutes because a key does not fix itself. A request the provider rejects (for example a bad model name) starts no cooldown. If all fail, the call answers `503 llm_unavailable` and lists which provider failed and how, never a key. With no key at all it answers `503 llm_not_configured` and says what to set.

`GET /llm/status` shows each provider's state (`ready`, `cooling_down` or `not_configured`) and `POST /llm/check` asks each one a tiny question. Setup is in the README. `SAHAYAK_LLM_PROVIDERS=mock` uses a scripted stand-in that needs no key.

### Refunds and approvals

The agent asks for a refund with its `request_refund` tool, only after the policy says the lines are eligible and the customer has said yes. There is no HTTP endpoint for creating one: money rules are not something a client can call around. Staff see and decide refunds through the endpoints above.

- **The limit.** A refund up to the workspace's `auto_approve_limit_minor` is issued at once (status `processed`, `decided_by` "Auto-approved (within the limit)"). A larger one is `pending_approval` and waits for a person. The limit counts everything already refunded or waiting on the same order, not only this request, so asking for the lines one at a time does not get under it.
- **One refund per line.** A line has at most one refund that still counts, enforced by the database. The same request repeated in the same conversation returns the refund that exists instead of making a second. A rejected refund stops counting, so the customer can ask again.
- **Deciding.** `approve` makes it `processed`, `reject` makes it `rejected`; both record who decided and when, and write `refund.approved` or `refund.rejected` to the audit log. Deciding the same way twice changes nothing (a double click is safe). Deciding the other way answers `409 refund_already_decided` and the first decision stands.
- **Telling the customer.** The decision is added to the conversation as a message from "Sahayak agent", in the language the customer was using (English, Hinglish or Hindi), with the note if there is one. The customer sees it in the same chat.
- **Limits on one conversation.** A conversation may ask for at most five refund lines, so a confused or manipulated model cannot ask without end.
- **Audit.** `refund.requested` (waiting), `refund.auto_approved`, `refund.approved` and `refund.rejected`, each with the order number, amount and reason.

Sahayak is the system of record for the decision. It does not move money: paying the customer back is the store's own job. A signed `refund.approved` webhook for that arrives with the public API.

### Knowledge base

The agent answers general questions (shipping, payments, sizes, care, exchanges, how returns work) from the store's own help articles, and cites the passage it used.

- **Ingest.** An article is markdown or plain text up to 40,000 characters. It is cut at its headings into passages of at most about 700 characters, and each passage is embedded together with its title and heading. A workspace can hold 100 articles. Titles are unique per workspace.
- **Search.** The question is embedded and the 20 nearest passages are taken (pgvector HNSW index on Postgres). They are ranked again by the question's own words, with a word in a title or heading counting for more, and kept only if the vector is close enough or enough of the words match. No passage clears the bar when the articles do not cover the question, and the agent then says so and offers a teammate instead of guessing.
- **Citations.** The agent's `search_knowledge_base` tool returns numbered passages (`n`, source title, section, text, document id). The agent writes the number after the sentence it supports, like `[1]`. The passages are stored in the conversation as the tool result, so a client can show the sources behind each `[n]`.
- **Embedders.** `SAHAYAK_EMBEDDINGS_PROVIDER=auto` uses Google's free `gemini-embedding-001` when `SAHAYAK_GOOGLE_API_KEY` is set and a built-in local embedder when it is not. Every vector has 768 numbers and is stored with the name of the model that made it. Search only looks at vectors made by the model configured now. After changing the embedder, call `POST /knowledge/reindex`; until then `stale_chunks` on the list and search answers shows how many passages are invisible to search. `make kb-check` tries the setup.
- **Local embedder.** It needs no key and no network and matches mostly on shared words, so it is good for tests, CI and a keyless demo but not as good as Google's at questions that share no words with the answer.
- **Audit.** `knowledge.created`, `knowledge.updated`, `knowledge.deleted`, `knowledge.reindexed` and `knowledge.examples_loaded`.

### Evaluations

The evaluation dataset checks that the agent keeps the promises the product makes. Reading is open to every role. Starting a run needs admin.

- `GET /evals/dataset`: how many cases there are, by category and language, and the gate thresholds.
- `GET /evals/dataset/cases` (filters `category`, `language`, `q`) and `GET /evals/dataset/cases/{case_id}`: the cases themselves, with what each one expects.
- `POST /evals/runs` (admin): runs the cases against the built-in **mock** model and keeps the result. Optional body `{"category": ["refund_flow"], "limit": 20}`. It answers when the run is done (about 30 seconds for all 205 cases) and only one run goes at a time (`409 eval_running`). A live run against real models is never started from the API because it spends the team's free API quota; use `make evals-live`.
- `GET /evals/runs` and `GET /evals/runs/{run_id}`: past runs, newest first, with the metrics, the pass rate of each category and language, and `gate_problems`, the reasons the run would not clear the release gate (empty when it does). A run of only some cases always lists a problem, so a quick look is never mistaken for the real result.
- `GET /evals/runs/{run_id}/cases` (filters `passed`, `category`) and `GET /evals/runs/{run_id}/cases/{case_id}`: how each case went, the checks that failed with the reason, and the whole conversation including tool calls.
- **Audit.** `evals.run` for runs started through the API.

Runs started from the command line (`python -m sahayak.evals run --save`) are stored the same way, with `triggered_by` set to `cli`.

### Voice

Voice is a call over a WebSocket. The server listens (speech to text), runs the same agent as the chat endpoints, and speaks the answer (text to speech). Without a Deepgram key none of it is switched on and nothing breaks: the console uses the browser's own speech and talks to the ordinary message endpoints.

- `POST /voice/sessions` (agent): starts a call. Optional body `{"conversation_id", "customer_id", "language": "multi" | "en" | "hi"}`; without `conversation_id` a new conversation with channel `voice` is created. The answer always says what to do next:
  - `mode: "deepgram"`, `reason: "ready"`: open the socket at `ws_path` with `?ticket=<ticket>`. The ticket is good for 60 seconds, for this one conversation, and is not a sign-in token. The response also has the audio formats (`input` 16 kHz, `output` 24 kHz, both 16-bit mono PCM) and `max_session_seconds`.
  - `mode: "browser"`, `reason: "not_configured"` or `"daily_limit"`: no key, or the workspace has used today's voice budget. Use browser speech.
- `GET /voice/status` (viewer): whether Deepgram is configured, which models, and today's use against the daily limits (`stt_seconds_used`, `tts_characters_used`, `sessions`, `exhausted`). The day is the workspace's own calendar day.
- `WS /voice/ws?ticket=...`: the call. Browsers do not apply CORS to sockets, so the `Origin` header is checked against `SAHAYAK_CORS_ORIGINS`. A bad socket is closed before it is accepted, with code `4401` (missing, expired or wrong ticket), `4403` (origin not allowed) or `4503` (voice not configured).

What goes over the socket:

| From the browser | Meaning |
| --- | --- |
| binary frames | microphone audio, 16 kHz 16-bit mono PCM. Turn on `echoCancellation` in `getUserMedia`, otherwise the agent hears itself |
| `{"type": "interrupt"}` | the customer started talking over the agent: stop playing, the answer is still saved |
| `{"type": "end"}` | hang up |

| From the server | Meaning |
| --- | --- |
| `ready` | the call is open, with the audio formats |
| `speech_started` | the customer began talking (a good moment to stop playback) |
| `transcript` | `{text, final}`: what is being heard, `final: true` once a sentence is finished |
| `user_turn` | the finished sentence that is now being answered |
| `agent_text` | one sentence of the answer, as a caption: `{text, voice}`. `voice: "server"` means audio follows; `"browser"` means the server cannot speak that language (Hindi, Hinglish), so read the text aloud with the device's voice |
| `audio_start`, binary frames, `audio_end` | that sentence, spoken |
| `agent_done` | `{status, interrupted}`: the turn is saved; `status` is `needs_human` when a person must take over |
| `error` | `{code, message}`: the turn or the speech failed. The caption was still sent, so the customer can read the answer |
| `limit` | `{reason}`: `daily_limit` or `session_time`. The call ends |

- **The budget.** `SAHAYAK_VOICE_DAILY_MINUTES` (default 30) of listening and `SAHAYAK_VOICE_DAILY_TTS_CHARACTERS` (default 20,000) of speaking per workspace per day, counted in the `voice_usage` table and charged while the call runs. It exists so a free trial credit lasts; raise it once you pay for the key.
- **One turn at a time.** What the customer says while the agent is still answering is queued and answered next.
- **Spoken text.** The agent is told to answer in one or two short sentences without lists, links or citation numbers for the voice channel. Before speaking, what is left is cleaned: order numbers are spelled out, emails are read as "name at domain dot com", and rupee amounts are said as words in the language of the sentence.
- **Languages.** Listening uses `SAHAYAK_DEEPGRAM_STT_LANGUAGE` (`multi` by default, which Deepgram documents for code-switching between a few languages; whether it copes with Hinglish well enough is what `make voice-check WAV=...` is for). Speaking with the Aura voices is English only, so a Hindi or Hinglish reply is not spoken through Deepgram: the caption is sent and the console reads it with a browser voice.
- **Audit.** Starting a call is not written to the audit log; the conversation and any refund it leads to are, as for chat.

### API keys

A store gets into the public API with a key. There are two kinds, and the difference is where each may live.

- **Publishable** (`pk_...`) goes into a web page. It can only start chats and write in the chat it started, and it works only from the pages named when it was made (`allowed_origins`, written as `https://shop.example.com`, no path). Anyone can read it in the page source, so it can do nothing that matters.
- **Secret** (`sk_...`) stays on the store's server. It may say who is chatting, and it is not tied to pages.

`GET /api-keys`, `POST /api-keys` and `DELETE /api-keys/{id}` are for admins. The key itself is in the answer to `POST` once and is not stored: only a hash is kept, so it cannot be shown again, only replaced. `DELETE` revokes at once and also ends the chats the key started. Making and revoking keys is in the audit log.

### Public API

For the store's website and server, under `/api/v1/public`. It looks like the console's chat endpoints with one difference that matters: it shows the customer's side only. Tool calls, tool results, the provider and the agent's notes are never in it, because they hold other customers' data and the agent's own workings.

- `POST /public/conversations`: start a chat with `X-Sahayak-Key: <key>`. Optional body `{"language"}`. The answer has `conversation_id` and a `token`. With a **secret** key the body may also say who is chatting, with `customer_email` or `customer_id`, and the agent then shows that customer's orders without asking for proof. A publishable key that tries gets `403 secret_key_required`.
- `GET /public/conversations/{id}`: what has been said, as `{role: "customer" | "assistant", text, sources}`. `status` is `needs_human` when a teammate has been asked to take over.
- `POST /public/conversations/{id}/messages`: send `{"text"}` and wait for the whole answer.
- `POST /public/conversations/{id}/messages/stream`: the same, as server-sent events. `token` carries a piece of the reply, `reset` means the text shown so far was the agent thinking aloud before it looks something up and should be cleared, then `done` (the finished replies, same shape as above) or `error`. Nothing else is sent.

After the first call, send `Authorization: Bearer <token>`. The token opens only the chat it was made for (other chats answer `404`, the same as one that does not exist), does not work in the console, and lasts `SAHAYAK_PUBLIC_CHAT_TOKEN_HOURS` (24). Replies cite help articles as `[1]`, `[2]`; each assistant message lists what they refer to in `sources`.

For browsers, the API answers CORS itself: a preflight is always answered, and a response is readable by a page only when that page may use the key. A page not on the key's list gets `403 origin_not_allowed`. This keeps other websites from using your publishable key. It is not authentication: a script that is not a browser can send any `Origin`, which is why a publishable key can do so little.

### Webhooks

Sahayak calls a URL of the store when something happens. Admins manage them: `GET /webhooks`, `POST /webhooks` (`{"url", "events"}`; the signing `secret` is in the answer once), `PATCH /webhooks/{id}` (`url`, `events`, `is_active`), `DELETE /webhooks/{id}`, `POST /webhooks/{id}/test` (sends a `ping` right now, once, and returns what the store answered) and `GET /webhooks/{id}/deliveries` (what was sent and how it went).

Events: `refund.requested` (a refund waits for a person), `refund.approved` (issued, by the policy limit or by a person) and `refund.rejected`.

```json
{
  "id": "6f1c…",
  "type": "refund.approved",
  "created_at": "2026-12-14T10:00:00+00:00",
  "workspace_id": "…",
  "data": {
    "refund_id": "…", "order_number": "SN-48213", "item": "Linen Kurta",
    "amount_minor": 249900, "currency": "INR", "status": "approved",
    "reason": "…", "auto_approved": false, "decided_by": "Team Member",
    "decision_note": null, "conversation_id": "…"
  }
}
```

Every request has `Sahayak-Event`, `Sahayak-Delivery` and `Sahayak-Signature: t=<unix seconds>,v1=<hex>`. The hex is the HMAC-SHA256, with the webhook's secret, of the text `<t>.<raw body>`. Check it against the **raw** body, compare in constant time and refuse a `t` more than five minutes old:

```python
import hmac, hashlib, time

def valid(secret: str, header: str, raw_body: bytes) -> bool:
    parts = dict(p.split("=", 1) for p in header.split(","))
    if abs(time.time() - int(parts["t"])) > 300:
        return False
    expected = hmac.new(secret.encode(), f"{parts['t']}.".encode() + raw_body, hashlib.sha256)
    return hmac.compare_digest(expected.hexdigest(), parts["v1"])
```

Answer with any 2xx within 10 seconds. Anything else is tried again after 30 seconds, 5 minutes, 30 minutes, 2 hours and 12 hours, then marked `failed` (`SAHAYAK_WEBHOOK_MAX_ATTEMPTS`, default 6 tries). Delivery is at least once, so use `Sahayak-Delivery` or the event `id` to ignore a repeat. Events are saved in the same transaction as the refund decision, so a decision is never lost because the server stopped, and nothing is sent for one that was rolled back.

A URL must use https and point at the public internet: addresses inside a private network, loopback and link-local (the cloud metadata service) are refused when it is added and again on every send, the connection goes to the address that was checked, and redirects are not followed. `SAHAYAK_WEBHOOK_ALLOW_PRIVATE=true` lifts this for trying things on localhost. Never set it in production.

### Limits

Kept in the memory of the server process, so with several processes each counts on its own and a restart clears them. Answers are `429` with `Retry-After` seconds.

| What | Limit (default) |
| --- | --- |
| Failed sign-ins | 3 counts: 5 per email and address, 20 per address, 50 per email, in 15 minutes. Right or wrong, a locked email is `429 login_locked`. The email is counted whether or not an account exists |
| Public API requests | 120 per minute per key |
| New public chats (publishable key) | 20 per hour per address |
| Public messages | 10 per minute per chat |
| Voice calls | 6 per minute per user, and 6 sockets per minute per address |
| Wrong email or phone for an order | 5 per conversation, then the agent stops looking up orders and hands the chat to a person |

Behind a reverse proxy, set `SAHAYAK_TRUST_PROXY=true` so the address is the one the proxy saw (the last `X-Forwarded-For` entry). Without a proxy leave it off, or anyone can claim any address.

### Money is in minor units

`auto_approve_limit_minor` is in paise, so `200000` is 2,000 rupees. Refunds up to this amount are issued by the agent. Anything above waits for a person. Integers avoid rounding errors that floats introduce with money.

## Errors

Every failure has the same shape:

```json
{
  "error": {
    "code": "insufficient_role",
    "message": "This needs the admin role or higher",
    "details": { "required": "admin", "current": "agent" },
    "request_id": "4f0c2a9e6d1b4c0f8a7e3b5d9c2e1f60"
  }
}
```

Branch on `code`. `message` is for people. `request_id` is also sent as the `X-Request-ID` header and is in the server log line for that request. Send your own `X-Request-ID` (8 to 64 letters, digits, `.`, `_`, `-`) and it is kept, so one id can follow a request across services.

| Status | Codes |
| --- | --- |
| 401 | `missing_token`, `invalid_token`, `token_expired` (refresh it), `invalid_credentials`, `invalid_refresh`; public API: `invalid_api_key`, `missing_credentials`, `invalid_chat_token`, `chat_expired` |
| 403 | `insufficient_role`, `role_not_allowed`, `no_workspace`; public API: `origin_not_allowed`, `key_required`, `secret_key_required` |
| 404 | `member_not_found`, `workspace_not_found`, `customer_not_found`, `order_not_found`, `conversation_not_found`, `refund_not_found`, `document_not_found`, `api_key_not_found`, `webhook_not_found`, `eval_run_not_found`, `eval_case_not_found`, `not_found` |
| 409 | `email_taken`, `already_member`, `last_owner`, `already_has_data`, `refund_already_decided`, `document_exists`, `eval_running` |
| 422 | `validation_error` (lists the fields, never the values), `invalid_timezone`, `new_user_needs_details`, `document_empty`, `too_many_documents`, `no_eval_cases`, `webhook_url_not_allowed`, `webhook_host_unknown`, `webhook_events_invalid` |
| 400 | `invalid_password` |
| 429 | `rate_limited`, `login_locked` (both with `Retry-After`) |
| 500 | `internal_error` (details are logged, not returned) |
| 503 | `voice_unavailable` (the speech service failed), `voice_key_rejected` (Deepgram refused the key, check `.env`), `llm_unavailable` (every AI provider failed, `details` lists each), `llm_not_configured` (no provider has a key), `embedding_unavailable` (the embedding service could not be reached or refused the key) |

Wrong email and wrong password both answer `401 invalid_credentials` with the same message, and take the same time, so the API does not reveal which emails have accounts.

## Not built yet

The limits are per process and in memory (see Limits above). Putting a real deployment behind a proxy that also limits is still a good idea, because every chat message spends free-tier AI requests. API keys cannot be limited to part of the API, and a secret key is a full-strength credential for the public API. Webhook secrets are stored in the clear, because signing needs them, and are only shown once. Per-amount approval roles (for example, only admins above a higher amount) are not built: any agent, admin or owner can decide a waiting refund.
