"""The agent as a LangGraph graph: ask the model, run the tools it asks for, ask again.

    START -> model --(no tool calls)--> END
              |  ^
     (tool calls) \\ \\___ tools
              |
              +--(too many rounds)--> give_up -> END

The graph is built once and holds no state of its own. Everything a run needs (the model, the
database session, where to send live events) comes in as ``AgentDeps`` when it starts. That
keeps it testable and lets Push 5 add an approval step without touching the rest.
"""

from __future__ import annotations

import json
import operator
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from sahayak.agent.tools import (
    AGENT_ACTOR,
    HandoffArgs,
    ToolContext,
    execute,
    handoff_to_human,
    tools_for,
)
from sahayak.llm import (
    ChatMessage,
    Completion,
    GenerationOptions,
    LLMProvider,
    StreamReset,
    TextDelta,
    ToolSpec,
)

Emit = Callable[[str, dict[str, Any]], Awaitable[None]]

GIVE_UP_TEXT = (
    "Sorry, I could not finish this on my own, so I have asked a teammate to take over. "
    "Maaf kijiye, main ise poora nahi kar paaya, isliye maine ek teammate ko bula liya hai."
)


class AgentState(TypedDict):
    messages: Annotated[list[ChatMessage], operator.add]
    steps: int  # how many times the model has been asked this turn
    max_steps: int


@dataclass(slots=True)
class AgentDeps:
    llm: LLMProvider
    ctx: ToolContext
    system_prompt: str
    emit: Emit
    options: GenerationOptions = GenerationOptions()


async def model_node(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    specs: list[ToolSpec] = [t.spec for t in tools_for(deps.ctx)]
    prompt = [ChatMessage("system", deps.system_prompt), *state["messages"]]
    final: Completion | None = None
    async for item in deps.llm.stream(prompt, specs, deps.options):
        if isinstance(item, TextDelta):
            await deps.emit("token", {"text": item.text})
        elif isinstance(item, StreamReset):
            await deps.emit("reset", {"provider": item.provider})
        else:
            final = item
    assert final is not None
    return {"messages": [final.as_message()], "steps": state["steps"] + 1}


async def tools_node(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    produced: list[ChatMessage] = []
    for call in state["messages"][-1].tool_calls:
        arguments = {"id": call.id, "name": call.name, "arguments": call.arguments}
        await deps.emit("tool_call", arguments)
        result = await execute(deps.ctx, call)
        await deps.emit("tool_result", {"id": call.id, "name": call.name, "ok": result.ok})
        produced.append(ChatMessage("tool", result.content, tool_call_id=call.id, name=call.name))
    return {"messages": produced}


async def give_up_node(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    """The model kept asking for tools. Stop, hand over, and tell the customer."""
    deps = runtime.context
    reason = "the assistant could not finish the request"
    await handoff_to_human(deps.ctx, HandoffArgs(reason=reason))
    await deps.emit("token", {"text": GIVE_UP_TEXT})
    # Every tool call needs an answer in the history, or the next turn is rejected by the
    # provider ("tool call without a result"). The calls the model just made will not be run.
    unanswered = [
        ChatMessage(
            "tool",
            json.dumps({"error": "this was not run because the conversation ran out of steps"}),
            tool_call_id=call.id,
            name=call.name,
        )
        for call in state["messages"][-1].tool_calls
    ]
    closing = ChatMessage("assistant", GIVE_UP_TEXT, provider=AGENT_ACTOR.label)
    return {"messages": [*unanswered, closing]}


def route_after_model(state: AgentState) -> str:
    if not state["messages"][-1].tool_calls:
        return END
    return "give_up" if state["steps"] >= state["max_steps"] else "tools"


def build_graph() -> Any:
    graph = StateGraph(AgentState, context_schema=AgentDeps)
    graph.add_node("model", model_node)
    graph.add_node("tools", tools_node)
    graph.add_node("give_up", give_up_node)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", route_after_model, ["tools", "give_up", END])
    graph.add_edge("tools", "model")
    graph.add_edge("give_up", END)
    return graph.compile()


AGENT_GRAPH = build_graph()
