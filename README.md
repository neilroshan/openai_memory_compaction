# Travel Concierge

An AI-powered travel concierge built with the [OpenAI Agents SDK](https://github.com/openai/openai-agents-python). It helps users plan and book flights, hotels, and travel insurance through a conversational interface, while maintaining persistent user preferences across sessions.

## Features

- Multi-turn conversation with automatic session trimming
- Global memory: durable preferences (seat type, baggage habits, hotel style) persisted across trips
- Session memory: trip-specific overrides captured per conversation
- Memory consolidation: session notes promoted to long-term global memory after each trip
- User profile injection: loyalty status, active visas, and insurance coverage surfaced in every prompt
- Memory precedence: session overrides global; latest message overrides all

## Project Structure

```
travel_concerige/
├── main.py        # Agent setup, hooks, and conversation loop
├── context.py     # TrimmingSession, memory rendering, and consolidation logic
├── state.py       # TravelState dataclass and seeded user state
├── tools.py       # save_memory_note function tool
└── pyproject.toml
```

## Setup

**Requirements:** Python 3.13.9+, [uv](https://github.com/astral-sh/uv)

```bash
# Install dependencies
uv sync

# Configure environment
cp .env_example .env
# Add your OpenAI API key to .env
```

## Running

```bash
uv run main.py
```

## Environment Variables

| Variable | Description |
|---|---|
| `OPENAI_API_KEY` | Your OpenAI API key |
