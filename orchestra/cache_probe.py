"""Prompt-cache check: does the engine's session keep hitting the cache turn after turn?

  python -m orchestra.cache_probe [--model haiku] [--cwd DIR] [--turns 3] [--switch MODEL]

Runs the same tiny prompts through two arms on the cheapest model and prints per-turn usage:
  cc      plain Claude Code options (claude_code preset, user/project/local settings, no append)
  engine  the options the engine builds for a real session (Crew lead prompt, end_session tool, hooks)
With --switch, the engine arm changes model after the last turn, then asks once more: that turn should
miss the cache (the one explicit break); a further same-model turn should hit again.
Runs in the RaBbLE-UI venv. Costs a few cents on haiku. Does not touch your sessions.
"""

import argparse
import asyncio
import os
import sys

PROMPTS = ["Reply with the single word: one.", "Reply with the single word: two.", "Reply with the single word: three.",
           "Reply with the single word: four.", "Reply with the single word: five."]


async def turn(client, text: str) -> dict:
    from claude_agent_sdk import ResultMessage
    await client.query(text)
    async for msg in client.receive_response():
        if isinstance(msg, ResultMessage):
            return dict(msg.usage or {}) | {"cost": msg.total_cost_usd or 0.0}
    return {}


def row(label: str, u: dict) -> str:
    read, make, fresh = (int(u.get(k) or 0) for k in ("cache_read_input_tokens", "cache_creation_input_tokens", "input_tokens"))
    total = read + make + fresh
    return f"  {label:<14} read {read:>7}  write {make:>7}  fresh {fresh:>6}  hit {100 * read / total if total else 0:5.1f}%  ${u.get('cost', 0):.4f}"


async def arm(name: str, options, prompts: list[str], switch: str | None) -> None:
    from claude_agent_sdk import ClaudeSDKClient
    print(f"{name}:")
    async with ClaudeSDKClient(options) as c:
        for i, p in enumerate(prompts, 1):
            print(row(f"turn {i}", await turn(c, p)))
        if switch:
            await c.set_model(switch)
            print(row(f"after ->{switch}", await turn(c, "Reply with the single word: switched.")))
            print(row("same again", await turn(c, "Reply with the single word: again.")))


async def main_async(args) -> None:
    from claude_agent_sdk import ClaudeAgentOptions
    from .serve import claude_factory
    cwd = os.path.abspath(args.cwd)
    prompts = PROMPTS[:args.turns]
    cc = ClaudeAgentOptions(system_prompt={"type": "preset", "preset": "claude_code"}, setting_sources=["user", "project", "local"],
                            cwd=cwd, model=args.model, permission_mode="default")
    await arm("cc", cc, prompts, None)
    backend = await claude_factory()({"cwd": cwd, "model": args.model})
    await arm("engine", backend.options(), prompts, args.switch)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m orchestra.cache_probe", description=__doc__.splitlines()[0])
    p.add_argument("--model", default="haiku")
    p.add_argument("--cwd", default=os.path.expanduser("~/RaBbLE-Collective"))
    p.add_argument("--turns", type=int, default=3)
    p.add_argument("--switch")
    a = p.parse_args(argv)
    asyncio.run(main_async(a))
    return 0


if __name__ == "__main__":
    sys.exit(main())
