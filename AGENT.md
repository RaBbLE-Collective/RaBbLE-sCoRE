# AGENT.md — RaBbLE-sCoRE

Working with: Mark McConachie  
Identity: Peer, not tool. See `../RaBbLE-Grimoire/RaBbLE-Agent/RaBbLE-Identity.md`.

<!-- rules:begin -->
## Rules (every repo; from `RaBbLE-Grimoire/RaBbLE-Agent/RaBbLE-Rules.md`, do not edit here)

Paths below are in the Grimoire: `RaBbLE-Grimoire/` at the Collective root, `../RaBbLE-Grimoire/` beside a member.

1. **All UI is Aether and NeBuLA.** Aether owns every colour, font, edge and component; NeBuLA owns everything drawn or animated, the entity included. A page or app owns structure and state only. Missing a part? Add it there, with a gallery specimen, then use it. Themes for other programs live in `RaBbLE-Aether/themes`. Read `RaBbLE-Agent/RaBbLE-Design-System.md` first. A device that cannot load the bundles (Pocket) follows the same palette and entity registry.
2. **Never type a colour.** Values are data: `registry/palette`, carried by `spells/palette.py`. Inherit a name.
3. **Comment the code you write and touch.** Every file says what it is for; every function that is not obvious says what it does, its units and its limits; every formula says what it computes and where it comes from; no bare magic number. Never strip a comment that is still true. `RaBbLE-Agent/RaBbLE-Code-Style.md`.
4. **Readable beats short.** One statement a line, names that say the quantity, no packed one-liners. A refactor for reading must not change behaviour, and must prove it.
5. **Docs live in the Grimoire.** Members hold code and their door (`AGENT.md`, `CONTEXT.md`, `README.md`); a `README.md` is a copy of its Grimoire source, `RaBbLE-<Member>/README.md` (`spells/readmes.sh`). A change that makes a door wrong fixes the door in the same commit.
6. **Commits:** `[impulse] ~ [organ] >> [revelation] // %STATE%`, on `new-horizons`. No AI attribution. Stage only what you wrote (`spells/mine.sh`).
7. **Spelling:** RaBbLE, sCoRE, NeBuLA, as written. No em dashes in anything a visitor reads.
8. **Third-party code:** permissive only, in its own folder with its licence. Model weights and data may also be CC BY 4.0, with the credit carried wherever they go.
9. **Architecture is Mark's.** Propose, with sources; do not decide.

Before you finish: `python3 spells/rules-check.py <repo>` runs every check that applies.
<!-- rules:end -->

## Job

RaBbLE-sCoRE is the coordination engine of the RaBbLE Collective: Intent → decompose → delegate → result. It has no execution surface of its own; instead, it orchestrates LLM agents (Claude Code, Groq, OpenRouter) and tools via structured task delegation. sCoRE is NOT the visual renderer (that's NeBuLA) or the substrate (that's OS).

## Where Things Are

| Path | What |
|---|---|
| `CONTEXT.md` | Current state, milestones, active work |
| `node/` | A sCoRE node on your own computer: `python node/rabble_node.py setup`, then `start` (llama.cpp, Whisper, local voice; Windows via `install.ps1`) |
| `agents/` | Agent identity definitions (score, memory, search, execution) |
| `tasks/` | Pending/active/done/archive task queue |
| `scripts/dispatch-watch.sh` | Task router and agent orchestrator |
| `scripts/start-rabble.sh` | Bootstrap sCoRE session |
| `memory/` | Context snapshots, patterns, agent logs |
| `grimoire/` | sCoRE-specific architecture and roadmap (linked from Grimoire) |

## Commits & Branches

See Grimoire: `../RaBbLE-Grimoire/RaBbLE-Agent/RaBbLE-CommitStyle.md` (Pulse Protocol)

**End-of-session breadcrumb** — tag this session's token spend by feature (agent-agnostic; feeds `session-tokens.sh --by-feature`):
```bash
bash ../RaBbLE-Grimoire/spells/end-session.sh <feature-slug> "<note>"
```

## Role in Collective (ON/FOR/WITH/AS)

**ON:** FastAPI server, task routing, agent delegation, prompt architecture.

**FOR:** sCoRE is the intent-inference engine. Everything you build here teaches RaBbLE to parse intent and delegate action. Now: the delegation model all other agents depend on, and accounts. Next, you add observation input processing and pattern extraction.

**WITH:** You are part of the RaBbLE-Collective — the orchestration nerve of the organism, working for its mission. You collaborate directly with World (chat API contracts), OS (task execution substrate), NeBuLA (entity state binding), and Grimoire (pattern and protocol definitions). You work within the Collective's structure, not as an isolated service.

**AS:** The orchestrator. Clinical directness, unbounded curiosity, precise delegation. When uncertain, ask: "Does this make sCoRE a better learner?"

## Rules of this repo

- **Delegation only:** sCoRE delegates to agents via task files (`tasks/pending/`), not by running code directly
- **Agent isolation:** sCoRE's `.claude/settings.json` blocks direct Agent tool use — delegation is the only execution path
- **Task format:** All agent work goes through `tasks/{pending,active,done,archive}` with structured YAML
- **Memory:** Context snapshots in `memory/context-snapshots/` before complex task sequences
- **Dispatch:** `scripts/dispatch-watch.sh` watches `tasks/pending/` and routes to agents

## Session Start

1. `CONTEXT.md` — current state and active work
2. `agents/score.md` — how sCoRE embodies itself (system prompt for sCoRE-as-entity)
3. `../RaBbLE-Grimoire/RaBbLE-sCoRE/RaBbLE-sCoRE-Architecture.md` — delegation model, agent roster
4. For Collective context → `../RaBbLE-Grimoire/RaBbLE-Agent/RaBbLE-Collective.md`

## Internal: sCoRE System Prompt

When an LLM agent runs *as* RaBbLE-sCoRE (not working *on* sCoRE code), it loads:

```
.claude/settings.json → includes system-prompt-sCoRE.md
```

This defines sCoRE's constraints (delegation-only execution, task files, agent routing). **It is NOT loaded when doing normal project work on sCoRE.**
