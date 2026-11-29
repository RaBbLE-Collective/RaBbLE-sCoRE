# RaBbLE-sCoRE

The agent router of the RaBbLE Collective. It receives requests (chat from [joinrabble.world](https://joinrabble.world), voice from [Pocket](https://github.com/RaBbLE-Collective/RaBbLE-Pocket)), picks a model or agent, and runs the Crew that turns a request into delegated work. It also holds the local harness: `rabble`, the RaBbLE terminal coding agent.

Live at [score.joinrabble.world](https://score.joinrabble.world/health).

## Quickstart

**Human.** Run the router locally. You need Python 3 and a free [Groq](https://console.groq.com) API key.

```sh
cp server/secrets.example server/.secrets    # set GROQ_API_KEY and JWT_SECRET (16+ characters)
DEMO_MODE=true ./harness/local.sh            # venv, server/.env, uvicorn on :8000
curl localhost:8000/health
```

For the terminal coding agent: `(cd tui && cargo build --release)`, then `scripts/rabble`.

**Agent.** Read `AGENT.md` in this folder, then `CONTEXT.md`. Work on `new-horizons`.

## Docs

All documentation is in the [Grimoire](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Architecture.md): [Architecture](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Architecture.md) · [Crew](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Crew.md) · [Local Pocket Beam](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Local-Pocket-Beam.md) · [Roadmap](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Roadmap.md) · [API, hosting, layout, dispatcher](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Reference.md)

## Licence

Source-available under the RaBbLE Sovereign Accord: free for personal use, commercial use by agreement. See [LICENSE](LICENSE).
