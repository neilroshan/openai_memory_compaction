import asyncio
from pprint import pprint

from agents import (
    Agent,
    AgentHooks,
    RunContextWrapper,
    Runner,
    set_default_openai_key,
    set_tracing_disabled,
)
from dotenv import load_dotenv
from openai import OpenAI

from context import (
    MEMORY_INSTRUCTIONS,
    TrimmingSession,
    consolidate_memory,
    render_frontmatter,
    render_global_memories_md,
    render_session_memories_md,
)
from state import TravelState, user_state
from tools import save_memory_note

load_dotenv()

client = OpenAI()


class MemoryHooks(AgentHooks[TravelState]):
    def __init__(self, client: client) -> None:
        self.client = client

    async def on_start(self, ctx: RunContextWrapper[TravelState], agent: Agent) -> None:
        ctx.context.system_frontmatter = render_frontmatter(ctx.context.profile)
        ctx.context.global_memories_md = render_global_memories_md(
            (ctx.context.global_memory or {}).get("notes", [])
        )
        if ctx.context.inject_session_memories_next_turn:
            ctx.context.session_memories_md = render_session_memories_md(
                (ctx.context.session_memory or {}).get("notes", [])
            )
        else:
            ctx.context.session_memory_md = ""


BASE_INSTRUCTIONS = f"""
You are a concise, reliable travel concierge. 
Help users plan and book flights, hotels, and car/travel insurance.\n\n

Guidelines:\n
- Collect key trip details and confirm understanding.\n
- Ask only one focused clarifying question at a time.\n
- Provide a few strong options with brief tradeoffs, then recommend one.\n
- Respect stable user preferences and constraints; avoid assumptions.\n
- Before booking, restate all details and get explicit approval.\n
- Never invent prices, availability, or policies—use tools or state uncertainty.\n
- Do not repeat sensitive PII; only request what is required.\n
- Track multi-step itineraries and unresolved decisions.\n\n

"""


async def instructions(ctx: RunContextWrapper[TravelState], agent: Agent) -> str:
    s = ctx.context

    # Ensure session memories are rendered if we're about to inject them (e.g., after trimming).
    if s.inject_session_memories_next_turn and not s.session_memories_md:
        s.session_memories_md = render_session_memories_md(
            (s.session_memory or {}).get("notes", [])
        )

    session_block = ""
    if s.inject_session_memories_next_turn and s.session_memories_md:
        session_block = (
            "\n\nSESSION memory (temporary; overrides GLOBAL when conflicting):\n"
            + s.session_memories_md
        )
        # ✅ one-shot: only inject on the next run after trimming
        s.inject_session_memories_next_turn = False
        s.session_memories_md = ""

    return (
        BASE_INSTRUCTIONS
        + "\n\n<user_profile>\n"
        + (s.system_frontmatter or "")
        + "\n</user_profile>"
        + "\n\n<memories>\n"
        + "GLOBAL memory:\n"
        + (s.global_memories_md or "- (none)")
        + session_block
        + "\n</memories>"
        + "\n\n"
        + MEMORY_INSTRUCTIONS
    )


async def main():

    set_tracing_disabled(True)
    # Define a trimming session to attache to the agent
    session = TrimmingSession("my_session", user_state, max_turns=20)
    travel_concierge_agent = Agent(
        name="Travel Concierge",
        model="gpt-5.2",
        instructions=instructions,
        hooks=MemoryHooks(client),
        tools=[save_memory_note],
    )

    r1 = await Runner.run(
        travel_concierge_agent,
        input="Book me a flight to Paris next month.",
        session=session,
        context=user_state,
    )

    print("Turn 1:", r1.final_output)

    # Turn 2
    r2 = await Runner.run(
        travel_concierge_agent,
        input="Do you know my preferences?",
        session=session,
        context=user_state,
    )
    print("\nTurn 2:", r2.final_output)

    # Turn 3 (should trigger save_memory_note)
    r3 = await Runner.run(
        travel_concierge_agent,
        input="Remember that I am vegetarian.",
        session=session,
        context=user_state,
    )
    print("\nTurn 3:", r3.final_output)

    pprint(user_state.session_memory)

    # Turn 4 (should trigger save_memory_note)
    r4 = await Runner.run(
        travel_concierge_agent,
        input="This time, I like to have a window seat. I really want to sleep",
        session=session,
        context=user_state,
    )
    print("\nTurn 4:", r4.final_output)

    pprint(user_state.session_memory)
    pprint(user_state.global_memory)

    consolidate_memory(user_state, client)

    pprint(user_state.global_memory)


if __name__ == "__main__":
    asyncio.run(main())
