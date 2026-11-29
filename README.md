<h1 align="center">RaBbLE-sCoRE</h1>

<p align="center">
  <b>The agent router for the RaBbLE Collective.</b><br>
  Chat and voice come in; the right model or agent answers.
</p>

<p align="center">
  <a href="https://score.joinrabble.world/health"><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fscore.joinrabble.world%2Fhealth&query=%24.version&label=live%20version&color=00f5ff&labelColor=0a0010&style=flat-square" alt="Version running on score.joinrabble.world"></a>
  <a href="https://score.joinrabble.world/health"><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fscore.joinrabble.world%2Fhealth&query=%24.status&label=health&color=00f5ff&labelColor=0a0010&style=flat-square" alt="Health of score.joinrabble.world"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-Sovereign%20Accord-00f5ff?labelColor=0a0010&style=flat-square" alt="RaBbLE Sovereign Accord"></a>
</p>

<p align="center">
  <a href="#quickstart"><b>Quickstart</b></a> ·
  <a href="https://score.joinrabble.world/health"><b>Live</b></a> ·
  <a href="#docs"><b>Docs</b></a> ·
  <a href="https://github.com/RaBbLE-Collective/RaBbLE-Collective"><b>The Collective</b></a>
</p>

sCoRE receives requests from the rest of the Collective: chat from [joinrabble.world](https://joinrabble.world) and voice from [Pocket](https://github.com/RaBbLE-Collective/RaBbLE-Pocket). It picks a model, streams the answer back, keeps accounts and sessions, and runs the Crew, RaBbLE's set of agent personas that turn a request into delegated work.

It also holds the local harness. `rabble` is RaBbLE's terminal coding agent: a Rust shell on an engine that drives a headless Claude Code.

> [!NOTE]
> Early, and run on a free-tier host that sleeps when idle, so the first request after a quiet spell can take about 30 seconds. `rabble` needs Claude Code installed; it adds the Crew and RaBbLE's persona on top of it, and does not replace it. The version in the badge is read from the running server, not from this file.

## Quickstart

**Human.** Run the router on your machine. You need Python 3 and a free [Groq](https://console.groq.com) API key.

```sh
cp server/secrets.example server/.secrets    # set GROQ_API_KEY and JWT_SECRET (16+ characters)
DEMO_MODE=true ./harness/local.sh            # venv, server/.env, uvicorn on :8000
curl localhost:8000/health
```

<details>
<summary><b>Chat with it, or start the terminal agent</b></summary>

<br>

`DEMO_MODE=true` allows chat without an account, from this machine only:

```sh
curl -N localhost:8000/api/v1/chat -H 'Content-Type: application/json' \
  -d '{"messages": [{"role": "user", "content": "hello"}]}'
```

For `rabble`, build the shell and run it. The engine starts itself if none is listening:

```sh
(cd tui && cargo build --release)
scripts/rabble
```

</details>

**Agent.** Read `AGENT.md` in this folder, then `CONTEXT.md`. Work on `new-horizons`.

## FAQ

**Is `rabble` a replacement for Claude Code?** No. It is RaBbLE's own face over a headless Claude Code, with the Crew attached.

**Where do the API routes, hosting and layout live?** In the [Reference](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Reference.md). Everything outside this README is in the Grimoire.

## Docs

[Architecture](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Architecture.md) · [Crew](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Crew.md) · [Local Pocket Beam](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Local-Pocket-Beam.md) · [Roadmap](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Roadmap.md) · [API, hosting and layout](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Reference.md)

## Licence

Source-available under the RaBbLE Sovereign Accord: free for personal use, commercial use by agreement. See [LICENSE](LICENSE).
