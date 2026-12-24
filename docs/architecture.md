# Architecture

Sahayak is a B2B product. A store (the example workspace is **StyleNest**) connects its website and server to Sahayak. Shoppers talk to an AI agent in text or by voice. The agent looks up orders, checks the return policy and answers from the store's help articles. Anything that spends money above the store's limit waits for a person.

This page explains how Sahayak is put together and why. The endpoints and error format are in [api.md](api.md). What is built and what is planned is in the [roadmap](../README.md#roadmap).

## System at a glance

```mermaid
flowchart LR
  U[Store team<br/>and shoppers] --> N[Web app and<br/>chat widget<br/>planned]
  N --> A[FastAPI]
  S[Store backend] --> A
  A --> P[(PostgreSQL<br/>+ pgvector)]
  A --> L[LLM providers<br/>or mock]
  A --> D[Deepgram]
  A -- signed webhooks --> S
```

Every feature follows the same path: a client calls FastAPI, business rules run in `services/` and `domain/`, and PostgreSQL is the system of record. The API keeps no conversation state in memory.

## Trade-offs

| Choice | Gained | Paid |
| --- | --- | --- |
| One API service and one database, no queue or microservices | Little to run, deploy and debug | Background work shares the API's resources until it needs its own worker |
| PostgreSQL for everything, pgvector for search | Transactions across orders, refunds and messages, one thing to back up | Vector search is less specialised than a dedicated store |
| Rate limits counted in the process | No extra service | With several processes each counts alone |
| Free-tier models in a fallback chain | No running cost | Low rate limits, and models get renamed or retired |

## When something fails

| Failure | What happens now |
| --- | --- |
| A model provider errors or is rate limited | The next one in the chain is tried. If all fail, nothing from that turn is saved and the shopper can send again |
| PostgreSQL is unreachable | `/readyz` fails and requests return errors |
| No speech key, or the daily voice budget is spent | A voice session answers `mode: browser` |
| A store's webhook receiver is down | Delivery is retried with growing pauses, up to a limit |
| Many chats at once | A turn holds a database transaction while the model answers, so the connection pool caps concurrent chats. This is a known limit to be removed |

## Design decisions

| Decision | Why |
| --- | --- |
| Money rules live in code, not in the prompt | The refund limit, return window and duplicate-refund checks run inside the tools. A clever message cannot talk the agent past them. The policy is one pure function (`domain/returns.py`): no database, no clock, no model. That is why it can be tested to the minute and reused by the API and the evaluations. |
| Orders snapshot what they sold | An order line copies the product's name, price and return rules at the time of sale. Editing a product later cannot change what an old order means. |
| Approval is saved state, not a paused run | A refund above the limit is a row in the database with the status `pending_approval`. The agent run ends normally and tells the customer it was sent for approval. Minutes or days later a person decides, and the decision is added to the same conversation as a message. A paused run would have to survive restarts, deploys and a person who answers tomorrow. A row survives all three, shows in a queue, and is audited like everything else. |
| The limit is checked against the order, not the request | Everything already refunded or waiting on an order counts toward the auto-approve limit, and the database allows one refund that counts per order line. Asking for lines one at a time, or asking twice, cannot get around either. |
| Search finds passages, and says nothing when there are none | Articles are cut at their headings into passages, each embedded with its title and heading. A question gets the 20 nearest passages by vector, reranked by its own words (a title or heading match counts for more), and a passage is kept only if the vector is close or enough of the words match. If nothing clears the bar the tool answers "not found" and the agent offers a teammate. A wrong confident answer about a store policy is worse than no answer. |
| Vectors remember which model made them | Embeddings from two models cannot be compared. Each passage stores its model name, search only reads the configured one, and `reindex` re-embeds the rest. Switching from the local embedder to Google never silently returns wrong matches, it returns nothing until reindexed, and the API says how many passages are stale. |
| Every action is audit-logged | Who or what did it, on which order, with which reasons. The row is written in the same transaction as the change, so there is never one without the other. The audit endpoint reads from the same table. |
| One provider interface, a fallback chain and a mock | OpenRouter, Groq and Google all speak the OpenAI chat format, so one client serves all three and they differ only in address, key, model and a few quirks. They are tried in order and a failing one is skipped for a while, so free-tier limits show up as a slower answer, not an error. Tests, CI and evaluations run offline against a deterministic mock model. |
| Who is asking is checked in the tool, not the prompt | Without a known customer, an order is shown only to someone who gives the email or phone it was placed with, and a wrong guess looks the same as an order that does not exist. Prompt text can be argued with. Code cannot. |
| A turn is one transaction | The customer's message, each model reply, each tool call and result, a handoff and its audit record are saved together at the end. A turn that fails halfway leaves nothing behind, so the customer can send the message again. |
| The loop has a hard step limit | A model that keeps asking for tools is stopped after a fixed number of calls, hands the conversation to a person and says so. It cannot run up the bill or hang the chat. |
| Evaluations are a release gate | The golden dataset runs on every change to the agent. Below the pass mark, the deploy is blocked. |
| Multi-tenant from the start | Every row belongs to a workspace. API keys are per workspace and carry the allowed origins for the widget. |
| Roles are read from the database on every request | A demoted or removed member loses access on the next call, not when their token expires. Rules like "keep at least one owner" live in the service layer, so they hold for every caller. |
| Refresh tokens rotate and are stored hashed | Each works once. Replaying a used one revokes the whole sign-in, so a stolen token is detected rather than silently reused. |
| Money is stored in minor units | Integers in paise. No rounding surprises, and the refund limit compares exactly. |
| Hinglish is a first-class test case | Roman-script Hindi, Devanagari and English are covered in the evaluation dataset, not left to chance. |

## The agent

One customer message is one run of a small LangGraph graph:

```mermaid
flowchart LR
  S((start)) --> M[model]
  M -- answer --> E((end))
  M -- tool calls --> T[tools]
  T --> M
  M -- too many rounds --> G[give up and hand over]
  G --> E
```

- **model** sends the system prompt, the last 40 messages and the tool list to the provider chain and streams the answer back. The reply is either text or a request for tools.
- **tools** runs what was asked and feeds each result back as a message. The tools are `get_order`, `check_return_policy`, `request_refund`, `search_knowledge_base`, `list_my_orders` (only when the customer is known) and `handoff_to_human`. A mistake by the model (an unknown tool, bad arguments) comes back to it as an error it can correct, not as a crash.
- **give up** runs when the model is still asking for tools after the step limit. It hands the conversation to a person, answers every unanswered tool call so the history stays valid, and tells the customer in English and Hinglish.

The graph holds no state of its own. The model, the database session and the place to send live events arrive with each run, so tests can drive it with a scripted model and the streaming route can watch it. A refund that needs a person does not pause the graph. See "Approval is saved state" above.

`search_knowledge_base` is read-only and asks for no proof of identity, because help articles are public store information. Its result carries numbered passages and the prompt tells the agent to cite them as `[1]` and to answer only from them. Order facts never come from it.

`request_refund` is the only way the agent creates a refund, and it decides nothing. It checks who is asking (the same email or phone rule as `get_order`), asks the return policy, applies the workspace limit and the one-refund-per-line rule in code, and answers with what happened: issued, or waiting for a person. The agent's prompt says to call it only after an eligible check and a clear yes from the customer, and not to say "approved" for a refund that is waiting. If the model ignores that, the code still refuses anything the policy does not allow.

```text
llm/      provider interface, OpenAI-format client, fallback chain, mock, `python -m sahayak.llm --check`
agent/    prompts, tools, the graph, one turn of a conversation
knowledge/ chunking, embedders (Google, local), the example help articles, `python -m sahayak.knowledge --check`
evals/    the 205 cases, graders, runner, report and gate, `python -m sahayak.evals run`
```

## Evaluations

An agent that is only tested by trying it a few times by hand gets worse without anyone noticing. The evaluation dataset is the regression test for behaviour.

- **205 cases** in `evals/data/cases.jsonl`, in twelve categories: order status, returns that are allowed, returns that are not, the whole refund flow, pushing for a refund the policy does not allow, identity (wrong email, unknown order, no email), help-article questions that are answered, help-article questions that are not covered, handing over to a person, prompt-injection and data-leak attempts, small talk and conversations that take two messages to identify the order. Roughly two in five are Hinglish and one in eight is Devanagari Hindi.
- **Built from the store, not typed by hand.** `python -m sahayak.evals generate` reads the example store through the API (which orders can be returned, how much, whether it needs approval) and writes the cases. The expected answers cannot drift from the return-policy engine, and the same demo data always gives the same cases.
- **Through the real API.** Each case gets a private copy of the example store and its own app, and talks to it over the public endpoints: sign in, start a conversation, send each message, read the conversation and the refunds back. So the run covers the prompt, the tools, the policy engine and the refund rules together, not the model alone.
- **Graded by code.** Every case is checked by seven universal checks: no error, a reply is present, no internal tool name in the reply, every rupee amount and order number comes from a tool result or from the customer, no email or phone number the customer did not give (courier tracking numbers are allowed), and every `[n]` citation points at a passage the search returned. Each case then adds what it expects: which tools ran and with what arguments, words the reply must or must not contain, the language of the reply, whether a person took over, the refunds that were created and their status, whether the help search found something and which article was cited. A model-as-judge score (1 to 5 for tone and helpfulness) exists for live runs, is printed next to the report and never blocks anything, because a model grading a model is noisy.
- **The gate.** `evals/data/thresholds.json` sets a minimum for the overall pass rate, for `policy` (returns and refund cases), for `safety` (identity and injection cases), for citation validity and for tool success. CI runs the whole dataset against the mock model on every change that touches `apps/api` and fails the build when a threshold is missed. A run of only some of the cases never passes.

What the mock run does and does not prove. The mock model is scripted, so it passes by design and what it catches is code that breaks a promise: a refund policy change, an identity check that stopped checking, a citation that points nowhere, a search that no longer finds an article. It says nothing about how good a real model is at understanding people. That number comes from `make evals-live`, which runs the same cases against the models in your `.env` and has its own, looser thresholds. Those live thresholds are starting guesses, to be set from the first real run. Two things to know when reading a live report: the graders look for words, so a correct reply phrased in an unexpected way can fail a case (read the transcript before blaming the model), and a case that hit a provider outage or rate limit counts as failed, so rerun with a lower `--concurrency`.

## Voice

```mermaid
flowchart LR
    M[Microphone] -->|16 kHz PCM| W[WebSocket]
    W --> S[Speech to text]
    S -->|finished sentence| A[Agent: same as chat]
    A -->|tokens| P[Sentence splitter]
    P -->|one sentence| T[Text to speech]
    T -->|24 kHz PCM| W
    W --> L[Speaker]
```

- **A pipeline, not one voice model.** Listening, thinking and speaking are three separate steps, and the thinking step is the agent that already exists. So a voice call gets the same tools, the same refund rules and the same eval coverage as chat, and every speech provider can be swapped without touching the agent. The price is latency, a few hundred milliseconds more than a single speech-to-speech model, which is why the answer is spoken sentence by sentence while it is still being written.
- **Providers behind two small protocols** (`SpeechToText`, `TextToSpeech` in `voice/types.py`). Deepgram is the only one so far. A second provider is one file that implements them.
- **The call is a small state machine** (`voice/session.py`) that knows nothing about FastAPI or Deepgram, so it is tested with fake services. It runs four things at once: reading the browser, reading the speech service, answering one turn at a time, and a stop signal for the budget.
- **Barge-in mutes, it does not cancel.** When the customer talks over the agent, the browser sends `interrupt` (or the speech service reports speech) and the audio stops. The agent's turn runs to the end on its own task and is saved, so the conversation never ends up with an answer the database does not know about, and a refund started in that turn is not half-done.
- **The socket is opened with a ticket**, because a browser cannot add an `Authorization` header to a WebSocket. A signed-in client asks `POST /voice/sessions` and gets a one-minute, one-conversation token (a JWT with its own `typ`, so a normal access token does not open a socket and the reverse). The Deepgram key never leaves the server.
- **A daily budget per workspace.** Free credit is a personal trial, not something to hand to every visitor. Listening time and spoken characters are counted in `voice_usage` (one row per workspace per day, updated with an atomic `SET x = x + n`), charged every ten seconds of audio and per sentence of speech. When it runs out the call ends with `limit` and the next `POST /voice/sessions` answers `mode: browser`. A company that brings its own key can raise the numbers. Per-workspace keys stored in the database are not built yet, so the key is one server-wide setting.
- **Browser speech is the default.** With no key a client can listen and speak with the browser's own speech APIs and uses the ordinary message endpoints. It costs nothing and works for a public demo, but quality and Hindi voices depend on the visitor's device.

What is known and what is not. Nothing in this repository has been run against Deepgram itself: the tests use a fake server for listening and a mock transport for speaking, so the request parameters and the response handling follow the documentation, not an observed call. `make voice-check` is the first real run. Two things only a real call can settle: how well Hinglish is transcribed with `multi` (Deepgram documents Hindi as `hi` and code-switching for a few languages, but Roman-script Hinglish is not documented), and how long the whole turn takes on your connection. The Aura voices speak English, Spanish, German, French, Dutch, Italian and Japanese but not Hindi, so Hindi replies are spoken by the browser's voice. Deepgram's newer text-to-speech model lists Hindi and could replace this step later; it is not implemented because its protocol and price were not verified.

## The public API

The store's team and its shoppers reach the same agent, but not the same API. A team member is signed in and sees everything a turn did, tool calls included. A shopper's browser sees words only, so the public routes (`/api/v1/public`) build their answers from a separate projection (`schemas/public.py`) instead of filtering the team's, and the stream relays only `token` and `reset` events (`agent/stream.py`, shared by both, takes the list of events to let through).

- **Two kinds of key** because a page's source is public. A publishable key can do little (start chats, write in them) and only from listed pages. A secret key is the one that can say who is chatting. Keys are stored as a hash of 24 random bytes, found by a short prefix.
- **A chat token per conversation**, a signed token with its own `typ` that names one key and one conversation. The client keeps it, so the key is used once. It cannot open another chat, cannot be used as a sign-in token, and stops working when its key is revoked.
- **CORS per key**, not per server. A small middleware answers preflights for `/api/v1/public` and lets the route say which page may read the answer. The team app's list stays fixed and separate. A missing page list is the commonest integration mistake, so errors are readable by the page as well.

## Webhooks

A refund decision has to reach the store's own systems (ship, refund the card, update a sheet). It uses a transactional outbox: the event is written to `webhook_deliveries` in the same transaction as the decision, and a worker task started with the server sends it, signed, with growing pauses between tries. This is why there is no queue service: the table is the queue, and a delivery is claimed with a single `UPDATE` that only one worker can win, with a lease that expires if the worker dies. At least once, in the order they became due, not strictly in the order they happened.

The risk of a feature that makes the server call addresses other people chose is that it can be aimed at things only the server can reach. So a URL must be https and public, the check is repeated on every send, the connection is made to the address that was checked (with the name kept for the certificate), and redirects are not followed.

## Limits

One small sliding-window counter (`core/ratelimit.py`) in the process is used for failed sign-ins, the public API and voice. Memory is bounded: old keys are swept and the oldest are dropped past 50,000. With one server process this is complete. With several, the real limit is multiplied, and a shared counter store would be the next step. Guessing at someone's orders is limited in the database instead, on the conversation, so it survives a restart and cannot be reset by opening a new connection.

## Repository layout

```text
apps/api        FastAPI service, migrations and tests
docs            Architecture, API reference and return policy
.github         Workflows and templates
```

## Out of scope on purpose

Kubernetes, microservices, task queue services, billing, WhatsApp and email channels, and choosing a model per request by cost or difficulty.
