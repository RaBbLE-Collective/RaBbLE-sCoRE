# CONTEXT.md — RaBbLE-sCoRE

```
epoch: 0 (Echo 0) | Episode 1 Genesis | version: 0.1.1 (root VERSION file) | status: active (live at score.joinrabble.world)
```

RaBbLE-sCoRE is the coordination server of the RaBbLE Collective.
Intent → decompose → delegate → result. No execution surface of its own.

---

## What Is Done

The first sessions (the delegation shell, the server merge) and their lessons: `../RaBbLE-Grimoire/RaBbLE-sCoRE/RaBbLE-sCoRE-Context-History.md`. Two that still bind: dispatch runs `claude -p < prompt_file`, and agents run from a temp directory because a project's `settings.json` applies to every session started in it.

### The Beam — RaBbLE-Pocket's voice (S243)

`server/beam.py`: WebSocket `/api/v1/beam` (beam protocol v0, `RaBbLE-Grimoire/RaBbLE-Pocket/RaBbLE-Pocket-Beam-Protocol.md`). Push-to-talk PCM in → Groq Whisper (`whisper-large-v3-turbo`) → RaBbLE persona + voice addendum on Groq `openai/gpt-oss-20b` (reasoning low; `BEAM_LLM_CHAIN`) with 8 turns of per-device memory → reply text streamed → Groq Orpheus speech (≤195-char chunks, first chunk at the first sentence) resampled to 16 kHz PCM. Voices daniel (default) / austin / troy, picked per turn by the device. Auth: `BEAM_DEVICE_TOKEN`, a member API key or JWT; never DEMO_MODE guest (`BEAM_ALLOW_GUEST=true` for LAN dev only). Measured on the Pocket: speech starts 1.5–2.2 s after release. Free Groq plan: Orpheus needs its terms accepted once in the console; limits are 100 requests/day, 1,200 tokens/min and **3,600 tokens/day (the one that bites: ~25 spoken replies a day, rolling 24 h)**. Over it, Groq 429s and the beam falls back to text without saying why: log the 429 body and tell the device (todo), cap spoken length, or move to Dev tier / the S244 vocoder.

**Deployed (S243):** `/api/v1/beam` on the cloud host (the Pocket points `>beam.url` at it; through `score.joinrabble.world` is untested); `BEAM_DEVICE_TOKEN` set on the service (and in local `server/.env`); without it the upgrade gets 403. Shares the Groq key, so the same daily speech cap.

Run locally for the Pocket: `cd server && BEAM_ALLOW_GUEST=true uv run --with-requirements requirements.txt uvicorn main:app --host 0.0.0.0 --port 8000` (firewall: 8000/tcp open).

**Known stale:** `DEFAULT_MODEL_CHAINS` in `server/llm.py` still lists Groq models the key no longer has (`llama-3.3-70b-versatile`, `llama-3.1-8b-instant`, `llama-4-scout`, `qwen3-32b`); a Groq 404 doesn't fall back, so the local medium tier likely errors. Not fixed yet.

### Hosted persistence, guests and translate (S338)

Render's disk is ephemeral, so users and invites moved from JSON files to sqlite (`server/db.py`, `score.db` under `DATA_DIR`, numbered SQL in `server/migrations/`, portable to Postgres). `server/snapshot.py` restores the db from R2 when the disk is fresh and re-uploads it after writes (30 s debounce, once more on shutdown). `server/storage.py` is the R2 client (hand-rolled SigV4 over httpx) and counts every request per month against `R2_CLASS_A_BUDGET` / `R2_CLASS_B_BUDGET`; at a budget R2 I/O stops and guest issuance returns 503 until next month. R2 unset = local-only. Env and defaults: `server/env.defaults`.

- `POST /api/v1/users/guest` (header `X-Guest-Secret` = `GUEST_ISSUE_SECRET`) issues a per-device guest (tier `guest`, handle `guest-xxxxxx`, Groq only, no sessions/workflows). All guests share `GUEST_DAILY_TURNS` per day on the beam and `/chat`.
- Beam `mode: "translate"` (`lang`, `speak`): `server/translate.py` prompt, replies like a voice turn; protocol in the Grimoire Beam doc.
- `GET /api/v1/admin/inventory` (counts and sizes only) and `GET /api/v1/admin/export` (tar.gz of db, audit log, transcripts on disk: pull it before a redeploy). Both admin only.
- Guests: `GUEST_PER_GUEST_DAILY_TURNS` (100) per guest on top of the shared pool; `GUEST_ISSUE_PER_HOUR` (30) caps issuance. A turn is spent only after rate limiting, TOO SHORT and STT pass.
- Never wipe data. Snapshots are never overwritten: `snapshots/score-<stamp>.db` + the R2 object `snapshots/latest`.json (key, sha256, user/invite counts), newest `SNAPSHOT_KEEP` (8) kept, pruned only after a newer upload and never the pointer's object. Uploads need `PRAGMA integrity_check` and no >10% drop in users/invites versus the last snapshot (`SNAPSHOT_ALLOW_SHRINK=1` to allow on purpose); restores verify and fall back to older snapshots.
- Nothing runs silently empty: "no snapshot found" is a restore failure (local db, uploads OFF, ERROR log, retry every 5 min, state in `/admin/inventory` r2.snapshots, remembered across a restart via `.restore-pending`). **First boot of a new bucket:** set `R2_ALLOW_FRESH_START=1` for that one boot; it works only if the bucket holds no snapshot-looking object under any prefix and `snapshots/INITIALIZED` is absent (written after the first upload; delete it deliberately to ever re-init). Unset the flag afterwards.
- Guests also stop while any Groq rate-limit window (from the `x-ratelimit-*` headers of chat, STT and TTS calls, `server/groqmeter.py`) is over `GUEST_GROQ_CUTOFF` (0.5) used; values and cutoff state are in `/admin/inventory` `groq`. Cold start (no headers yet) falls back to the daily pools. Groq's speech limits (audio seconds, the ~100 TTS requests/day) are covered only as far as Groq sends them in headers.
- Security: API keys are stored as sha256 (`sha256:...`; plaintext only in the issuing response). The R2 snapshot and `/admin/export` still hold every account, BYO keys (Fernet under `JWT_SECRET`) and the transcripts on disk: treat the bucket, its token and the export as secrets. Old `data/users/*.json` files, if present, keep their plaintext keys.
- The audit log defaults to `DATA_DIR/audit.jsonl` (`AUDIT_LOG_PATH` empty); the export includes only that file. `X-Admin-Key` alone authorizes the admin routes.
- Beam history and kept notes are still in memory. `/chat` transcripts only; beam voice, translate and capture turns are not recorded.

### The Crew — `rabble` wraps Claude Code (S273)

`crew/rabble.py` (+ `scripts/rabble`, linked to `~/.local/bin/rabble` by RaBbLE-OS `layerctl apply claude-code`) opens an interactive Claude Code session as **RaBbLE**, lead of the Crew, with the eight organs (GoBbLE, QuiBbLE, CoBbLE, CrumBbLE, NiBbLE, the Archivist, BaBbLE, DaBbLE) available as agent-team teammates. Persona specs are canonical in `RaBbLE-Grimoire/RaBbLE/Crew/`; this repo holds only the Claude Code adapter. Run it from the Collective root, never from inside this repo (`.claude/settings.json` here blocks Bash and Agent). Design: `RaBbLE-Grimoire/RaBbLE-sCoRE/RaBbLE-sCoRE-Crew.md`. Positional `rabble "msg"` stays reserved for L-09.

## What Is Not Done Yet

### Genesis checklist

| Item | Status |
|---|---|
| `harness/` path bug fixed (`server/` not `services/intelligence/`) | Done |
| `server/main.py` and `GET /health` report the root `VERSION` file | Done (S324) |
| `server/api_test.py` Python test client | Done |
| `harness/local.sh` starts server successfully | Needs verification |
| Cloud deploy live | Done — https://score.joinrabble.world/health ✓ |
| A deploy spell | Pending: `../RaBbLE-Grimoire/spells/render-ctl.sh` covers status and env |
| `v0.1.0` and `genesis` tagged on `main` | Done: released as `v0.1.1` on `main` (superseded S376: the Genesis pull request is merged; the Episode line is `genesis/0.1.x`) |

### After Genesis

| Item | Notes |
|---|---|
| Full coordination loop E2E verified | RaBbLE shell built; execution round-trip needs clean test run |
| Memory agent wired into sCoRE decisions | sCoRE reads `memory/patterns/` before delegating |
| `start-rabble.sh` lifecycle for all agent sessions | memory/search/execution start/stop |
| Context snapshots written by sCoRE | `memory/context-snapshots/` currently empty |
| Server routes → task pipeline | Wire `/api/v1/chat` through sCoRE's file-based dispatch |
| GitHub remote + CI | Deferred |

---

## How to Run RaBbLE

```bash
cd RaBbLE-sCoRE
bash scripts/rabble-shell.sh
```

That's it. The shell auto-starts dispatch, warms up sCoRE, and drops you into the REPL.

### Alternatively, full session suite:

```bash
bash scripts/start-rabble.sh
tmux attach -t rabble-score
```

### Health check:

```bash
bash scripts/status.sh
```

---

## Reading Order for a New Session

1. This file (`CONTEXT.md`) — you are here
2. `AGENT.md` — rules and workspace map
3. `agents/score.md` — sCoRE identity (what RaBbLE IS internally)
4. `CLAUDE.md` — how sCoRE identity is injected into the session
5. `../RaBbLE-Grimoire/RaBbLE-sCoRE/RaBbLE-sCoRE-Architecture.md` — system design
6. `memory/patterns/dispatch-print-mode.md` — dispatch lesson (first breath)
7. `memory/patterns/agent-isolation.md` — settings.json scope lesson
8. `../RaBbLE-Grimoire/RaBbLE-sCoRE/RaBbLE-sCoRE-Roadmap.md` — milestones and trajectory

For Collective context: `../RaBbLE-Grimoire/RaBbLE-Agent/RaBbLE-Collective.md`
