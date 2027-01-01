import os, json, time
from dotenv import load_dotenv
# a node (node/rabble_node.py) passes every setting itself: a developer's .env must not leak into it
if not os.getenv("SCORE_NODE"):
    load_dotenv()

import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

import auth
import llm
import agents
import audit
import guests
import snapshot
import rate_limit
import tools
import transcripts
import usage
import workflows as wf_store
import users as user_store
import sessions as session_store
from auth_routes import router as auth_router, member_router
from accounts_routes import router as accounts_router
from devices_routes import router as devices_router
import pocket_store
from pocket_routes import router as pocket_router
from cosmos_blobs import router as cosmos_router
from usage_routes import router as usage_router
from beam import router as beam_router
from node import router as node_router
from grimoire_mcp import router as mcp_router
from mcp_oauth import router as mcp_oauth_router

logger = logging.getLogger("rabble")
logging.basicConfig(level=logging.INFO)

auth.startup_guard()   # raises on DEMO_MODE + non-loopback bind
if auth.DEMO_MODE:
    logger.warning(
        "DEMO_MODE is on: unauthenticated guests allowed from %s",
        "ANY address (DEMO_MODE_PUBLIC)" if auth.DEMO_MODE_PUBLIC else "loopback only",
    )

def _read_version() -> str:
    """sCoRE's version: the root VERSION file (RaBbLE-Versioning.md section 2)."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "VERSION")
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return "0.0.0+unknown"


VERSION = _read_version()

# The interactive docs (/docs, /redoc, /openapi.json) map every route, admin included: free
# reconnaissance on a public instance. Off unless API_DOCS=true (a laptop may turn them on).
_API_DOCS = os.getenv("API_DOCS", "false").strip().lower() in ("1", "true", "yes")

@asynccontextmanager
async def _lifespan(_app):
    await snapshot.start()   # R2: restore the db if the disk is fresh, then snapshot after writes
    try:
        yield
    finally:
        try:
            await transcripts.stop()   # flush buffered transcripts to R2 before the final db snapshot
        except BaseException:
            logging.getLogger("rabble.main").exception("transcripts.stop() failed; continuing to the db flush")
        finally:
            await snapshot.stop()    # one last upload on graceful shutdown: ALWAYS runs


app = FastAPI(
    lifespan=_lifespan,
    title="RaBbLE",
    description="Benevolent Behavioral Learning Engine — Agentic Intelligence API",
    version=VERSION,
    docs_url="/docs" if _API_DOCS else None,
    redoc_url="/redoc" if _API_DOCS else None,
    openapi_url="/openapi.json" if _API_DOCS else None,
)


def _cors_origins() -> list[str]:
    """CORS_ORIGINS (comma-separated) wins everywhere.  Without it, the public cloud
    demo (DEMO_MODE_PUBLIC) keeps FRONTEND_URL (default *); any other instance, a local
    one, allows no cross-origin pages at all."""
    explicit = os.getenv("CORS_ORIGINS", "").strip()
    if explicit:
        return [o.strip() for o in explicit.split(",") if o.strip()]
    if not auth.DEMO_MODE_PUBLIC:
        return []
    raw = os.getenv("FRONTEND_URL", "*").strip()
    if not raw or raw == "*":
        return ["*"]
    return [o.strip() for o in raw.split(",") if o.strip()]


_CORS_ORIGINS = _cors_origins()

app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_credentials="*" not in _CORS_ORIGINS,   # chat auth is Bearer/X-API-Key; only the /api/v1/auth refresh cookie is a cookie (same-origin via the Worker proxy)
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(accounts_router)   # AC2 sign-in (accounts.py)
app.include_router(devices_router)   # AC7 device keys (devices.py)
app.include_router(pocket_router)   # Pocket notes and conversations per member (pocket_store.py)
app.include_router(usage_router)   # usage totals, limits and the account event log (usage.py)
app.include_router(cosmos_router)  # sealed backup blobs, ciphertext only (cosmos_blobs.py)
app.include_router(member_router)
app.include_router(beam_router)   # RaBbLE-Pocket's voice link (beam.py)
app.include_router(node_router)   # laptop node link (node.py)
app.include_router(mcp_oauth_router)   # OAuth for the MCP: well-known metadata, register, login page, token (mcp_oauth.py)
app.include_router(mcp_router)   # the Collective MCP: Grimoire read tools for Claude web and remote Claude Code (grimoire_mcp.py)


# ── Request models ─────────────────────────────────────────────────────────────

class ChatRequest(BaseModel):
    messages:      list[dict]
    model_tier:    str = "auto"
    workflow_type: str = "default"
    # Members only: keep both sides of this turn in that saved conversation (see pocket_routes.py). Optional.
    conversation_id: str | None = Field(default=None, max_length=64)

    @field_validator("model_tier")
    @classmethod
    def _validate_tier(cls, v: str) -> str:
        if v not in {"auto", "fast", "medium", "strong"}:
            raise ValueError("model_tier must be one of: auto, fast, medium, strong")
        return v

    @field_validator("workflow_type")
    @classmethod
    def _validate_workflow_type(cls, v: str) -> str:
        valid = set(agents.WORKFLOW_TYPES) | {"default"}
        if v not in valid:
            raise ValueError(f"workflow_type must be one of: {', '.join(sorted(valid))}")
        return v


class WorkflowCreateRequest(BaseModel):
    goal:          str
    workflow_type: str = "default"
    model_tier:    str = "medium"

    @field_validator("model_tier")
    @classmethod
    def _validate_tier(cls, v: str) -> str:
        if v not in {"fast", "medium", "strong"}:
            raise ValueError("model_tier must be fast, medium, or strong")
        return v

    @field_validator("workflow_type")
    @classmethod
    def _validate_workflow_type(cls, v: str) -> str:
        valid = set(agents.WORKFLOW_TYPES) | {"default"}
        if v not in valid:
            raise ValueError(f"workflow_type must be one of: {', '.join(sorted(valid))}")
        return v


class WorkflowStepRequest(BaseModel):
    message: str


class SessionCreateRequest(BaseModel):
    resume: bool = True


class SessionMessageRequest(BaseModel):
    content: str
    model_tier: str = "auto"


def _last_question(messages: list[dict]) -> str:
    """The newest thing the person typed, for looking facts up; "" when it is not plain text."""
    for message in reversed(messages):
        if message.get("role") == "user":
            content = message.get("content")
            return content if isinstance(content, str) else ""
    return ""


def build_session_prompt(user: dict, workflow_type: str = "default", model_tier: str = "medium",
                         question: str = "") -> str:
    base = agents.rabble_system_prompt(workflow_type, model_tier, question=question)
    intention = user.get("intention", "")
    handle = user.get("handle", "")
    if intention:
        base += f"\n\n---\nYou are speaking with {handle}. Their intention: {intention}"
    return base


def _load_user_profile(user_token: dict) -> dict:
    """
    Merge file-backed profile data into the token claims dict.
    Decrypts BYO key if present so resolve_user_chain can use it.
    Falls back to token-only data if profile not found.
    """
    profile = user_store.get_user(user_token["sub"])
    if not profile:
        return user_token
    merged = {**user_token, **{
        "handle":      profile.handle,
        "intention":   profile.intention,
        "llm_backend": profile.llm_backend,
        "tier":        profile.tier,
    }}
    if profile.byo_key_enc:
        try:
            merged["byo_key_plain"] = user_store.decrypt_key(profile.byo_key_enc)
        except Exception:
            pass
    return merged


async def _resolve_tools(
    messages: list[dict],
    system_prompt: str,
    tier: str,
    user: dict | None = None,
) -> list[dict]:
    """Run a tool-calling pre-pass for medium/strong tiers.

    If the LLM decides to call a tool, execute it and return messages augmented
    with the tool result so the streaming pass has full context. On fast tier or
    any error, returns the original messages unchanged.
    """
    if tier == "fast":
        return messages
    sink: dict = {}
    t0 = time.monotonic()
    try:
        try:
            result = await llm.chat_with_tools(
                messages, system_prompt, tools.ALL_TOOLS, model_tier=tier, user=user, sink=sink
            )
        except Exception:
            usage.record(user or "unknown", "tool", workflow="tools", status=502, ms=(time.monotonic() - t0) * 1000, **sink)
            raise
        usage.record(user or "unknown", "tool", workflow="tools", status=200, ms=(time.monotonic() - t0) * 1000, **sink)
        if result["type"] != "tool_call":
            return messages
        doc = result["arguments"].get("doc", "?")
        logger.info("tool call name=%s doc=%s", result["name"], doc)
        content = await tools.execute_tool(result["name"], result["arguments"])
        return messages + [{
            "role": "user",
            "content": (
                f"[Grimoire · {doc}]\n\n{content}\n\n[/Grimoire]\n\n"
                "Please answer using this context."
            ),
        }]
    except Exception as exc:
        logger.warning("tool pre-pass failed: %s — continuing without tools", exc)
        return messages


# ── Health ─────────────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok", "entity": "RaBbLE", "version": VERSION}


# ── Time ───────────────────────────────────────────────────────────────────────
# sCoRE serves the time to RaBbLE-Pocket, the app and any client. Public: nothing
# about the user, only rate limited. ?tz=America/New_York adds that zone's local time.

@app.get("/api/v1/time")
async def server_time(request: Request, tz: str | None = None):
    rate_limit.apply_ip_limit(request.client.host)
    try:
        return tools.server_time(tz)
    except (tools.ZoneInfoNotFoundError, ValueError):
        raise HTTPException(status_code=400, detail=f"unknown time zone: {tz}")


# ── Status ─────────────────────────────────────────────────────────────────────

@app.get("/api/v1/status")
async def status(request: Request, user: dict = Depends(auth.require_user)):
    rate_limit.apply_ip_limit(request.client.host)
    return {
        "user": {
            "id":   user["sub"],
            "name": user["name"],
            "tier": user.get("tier", "free"),
        },
        "providers":      ["groq", "openrouter"],
        "workflow_types": agents.WORKFLOW_TYPES,
        "model_tiers":    ["fast", "medium", "strong"],
        "demo_mode":      auth.DEMO_MODE,
    }


# ── Chat — streaming ───────────────────────────────────────────────────────────

def _keep_web_turn(user_id: str, cid: str, messages: list[dict], reply: str) -> None:
    """Save the member's last message and RaBbLE's reply to the conversation. A store failure never breaks the stream."""
    try:
        last = next((m for m in reversed(messages) if m.get("role") == "user" and isinstance(m.get("content"), str)), None)
        if last and last["content"].strip():
            pocket_store.add_turns(user_id, cid, "web", [("user", last["content"]), ("assistant", reply)])
    except Exception as exc:
        logger.warning("chat could not keep the turn: %s", type(exc).__name__)


@app.post("/api/v1/chat")
async def chat(
    req:     ChatRequest,
    request: Request,
    user:    dict = Depends(auth.require_user),
):
    user_id   = user["sub"]
    user_tier = user.get("tier", "free")

    if req.model_tier == "auto":
        routed_tier, detected_wf = agents.classify_request(req.messages)
        wf_type = req.workflow_type if req.workflow_type != "default" else detected_wf
    else:
        routed_tier = req.model_tier
        wf_type     = req.workflow_type

    rate_limit.apply_user_limit(user_id, routed_tier, user_tier)
    guests.require_turn(user)   # after the per-user limiter: a throttled request spends no guest turn
    usage.check(user, "turn")   # the account's own allowance, before any model is called

    keep_to = None   # the saved conversation this turn is added to, when the caller named one and may keep it
    if req.conversation_id:
        if not pocket_store.persists(user):
            raise HTTPException(403, "Only members keep conversations.")
        if not pocket_store.owns(user_id, req.conversation_id):
            raise HTTPException(404, "No such conversation")
        keep_to = req.conversation_id

    user_profile = _load_user_profile(user)
    system_prompt = agents.rabble_system_prompt(wf_type, routed_tier, question=_last_question(req.messages))
    logger.info("chat user=%s tier=%s wf=%s", user_id, routed_tier, wf_type)
    audit.log(user_id=user_id, action="chat", tier=routed_tier, workflow_type=wf_type, status=0)

    chat_messages = await _resolve_tools(req.messages, system_prompt, routed_tier, user_profile)

    async def _stream():
        assistant_chunks: list[str] = []
        sink: dict = {}
        t0, status = time.monotonic(), 499   # 499: the client went away before the end
        try:
            async for chunk in llm.stream_chat(chat_messages, system_prompt, model_tier=routed_tier, user=user_profile, sink=sink):
                assistant_chunks.append(chunk)
                yield f"data: {json.dumps(chunk)}\n\n"
            full_response = "".join(assistant_chunks)
            status = 200
            yield "data: [DONE]\n\n"
            audit.log(user_id=user_id, action="chat", tier=routed_tier, workflow_type=wf_type, status=200)
            if keep_to and full_response.strip():
                _keep_web_turn(user_id, keep_to, req.messages, full_response)
            await transcripts.record(
                messages=chat_messages + [{"role": "assistant", "content": full_response}],
                tier=routed_tier,
                workflow_type=wf_type,
            )
        except Exception as exc:
            status = 500
            logger.error("chat stream error user=%s: %s", user_id, exc)
            audit.log(user_id=user_id, action="chat", tier=routed_tier, workflow_type=wf_type, status=500, error=str(exc))
            yield f"data: {json.dumps('[RaBbLE: all providers unreachable — ' + str(exc) + ']')}\n\n"
            yield "data: [DONE]\n\n"
        finally:
            usage.record(user, "turn", workflow=wf_type, status=status, ms=(time.monotonic() - t0) * 1000, **sink)

    return StreamingResponse(_stream(), media_type="text/event-stream")


# ── Chat — non-streaming ───────────────────────────────────────────────────────

@app.post("/api/v1/chat/complete")
async def chat_complete(
    req:     ChatRequest,
    request: Request,
    user:    dict = Depends(auth.require_user),
):
    user_id   = user["sub"]
    user_tier = user.get("tier", "free")

    if req.model_tier == "auto":
        routed_tier, detected_wf = agents.classify_request(req.messages)
        wf_type = req.workflow_type if req.workflow_type != "default" else detected_wf
    else:
        routed_tier = req.model_tier
        wf_type     = req.workflow_type

    rate_limit.apply_user_limit(user_id, routed_tier, user_tier)
    guests.require_turn(user)   # after the per-user limiter: a throttled request spends no guest turn
    usage.check(user, "turn")

    user_profile = _load_user_profile(user)
    system_prompt = agents.rabble_system_prompt(wf_type, routed_tier, question=_last_question(req.messages))
    sink: dict = {}
    t0 = time.monotonic()
    try:
        content = await llm.complete_chat(req.messages, system_prompt, model_tier=routed_tier, user=user_profile, sink=sink)
        usage.record(user, "turn", workflow=wf_type, status=200, ms=(time.monotonic() - t0) * 1000, **sink)
        audit.log(user_id=user_id, action="chat_complete", tier=routed_tier, workflow_type=wf_type, status=200)
        return {"content": content, "workflow_type": wf_type, "tier": routed_tier}
    except Exception as exc:
        usage.record(user, "turn", workflow=wf_type, status=502, ms=(time.monotonic() - t0) * 1000, **sink)
        audit.log(user_id=user_id, action="chat_complete", tier=routed_tier, workflow_type=wf_type, status=500, error=str(exc))
        raise HTTPException(502, f"LLM error: {exc}")


# ── Workflows ──────────────────────────────────────────────────────────────────

@app.post("/api/v1/workflows", status_code=201)
async def create_workflow(
    req:     WorkflowCreateRequest,
    request: Request,
    user:    dict = Depends(auth.require_member),
):
    user_id   = user["sub"]
    user_tier = user.get("tier", "free")

    rate_limit.apply_user_limit(user_id, req.model_tier, user_tier)
    usage.check(user, "turn")

    record = wf_store.create(user_id, req.workflow_type, req.goal, req.model_tier)
    wf_id  = record["id"]

    init_content = f"Begin a {req.workflow_type} workflow. The goal is: {req.goal}"
    wf_store.add_message(wf_id, "user", init_content)
    wf_store.set_state(wf_id, "running")

    system_prompt = agents.rabble_system_prompt(req.workflow_type, req.model_tier)
    sink: dict = {}
    t0 = time.monotonic()
    try:
        response = await llm.complete_chat(
            [{"role": "user", "content": init_content}],
            system_prompt,
            model_tier=req.model_tier,
            user=_load_user_profile(user),
            sink=sink,
        )
        usage.record(user, "turn", workflow=f"workflow:{req.workflow_type}", status=200, ms=(time.monotonic() - t0) * 1000, **sink)
        wf_store.add_message(wf_id, "assistant", response)
        wf_store.set_state(
            wf_id, "awaiting_input",
            step={"step": 0, "type": "init", "response": response},
            result=response,
        )
        audit.log(user_id=user_id, action="workflow_create", workflow_type=req.workflow_type, tier=req.model_tier, status=201)
    except Exception as exc:
        usage.record(user, "turn", workflow=f"workflow:{req.workflow_type}", status=502, ms=(time.monotonic() - t0) * 1000, **sink)
        wf_store.set_state(wf_id, "failed", result=str(exc))
        audit.log(user_id=user_id, action="workflow_create", workflow_type=req.workflow_type, tier=req.model_tier, status=502, error=str(exc))
        raise HTTPException(502, f"Workflow init failed: {exc}")

    record = wf_store.get(wf_id, user_id)
    return {
        "id":         wf_id,
        "type":       record["type"],
        "state":      record["state"],
        "goal":       record["goal"],
        "response":   record["result"],
        "step_count": len(record["steps"]),
    }


@app.get("/api/v1/workflows/{wf_id}")
async def get_workflow(wf_id: str, user: dict = Depends(auth.require_member)):
    record = wf_store.get(wf_id, user["sub"])
    return {
        "id":         record["id"],
        "type":       record["type"],
        "state":      record["state"],
        "goal":       record["goal"],
        "messages":   record["messages"],
        "steps":      record["steps"],
        "result":     record["result"],
        "step_count": len(record["steps"]),
        "created_at": record["created_at"],
        "updated_at": record["updated_at"],
    }


@app.post("/api/v1/workflows/{wf_id}/step")
async def workflow_step(
    wf_id:   str,
    req:     WorkflowStepRequest,
    request: Request,
    user:    dict = Depends(auth.require_member),
):
    user_id   = user["sub"]
    user_tier = user.get("tier", "free")

    record = wf_store.get(wf_id, user_id)
    if record["state"] not in ("awaiting_input", "pending"):
        raise HTTPException(400, f"Workflow is '{record['state']}' — cannot accept input now")

    rate_limit.apply_user_limit(user_id, record["model_tier"], user_tier)
    usage.check(user, "turn")

    wf_store.add_message(wf_id, "user", req.message)
    wf_store.set_state(wf_id, "running")

    system_prompt = agents.rabble_system_prompt(record["type"], record["model_tier"])
    messages = wf_store.get(wf_id, user_id)["messages"]

    sink: dict = {}
    t0 = time.monotonic()
    try:
        response = await llm.complete_chat(messages, system_prompt, model_tier=record["model_tier"], user=_load_user_profile(user), sink=sink)
        usage.record(user, "turn", workflow=f"workflow:{record['type']}", status=200, ms=(time.monotonic() - t0) * 1000, **sink)
        step_num = len(record["steps"])
        wf_store.add_message(wf_id, "assistant", response)
        wf_store.set_state(
            wf_id, "awaiting_input",
            step={"step": step_num, "type": "exchange", "response": response},
            result=response,
        )
        audit.log(user_id=user_id, action="workflow_step", workflow_type=record["type"], tier=record["model_tier"], status=200)
        return {
            "id":       wf_id,
            "state":    "awaiting_input",
            "response": response,
            "step":     step_num,
        }
    except Exception as exc:
        usage.record(user, "turn", workflow=f"workflow:{record['type']}", status=502, ms=(time.monotonic() - t0) * 1000, **sink)
        wf_store.set_state(wf_id, "failed", result=str(exc))
        audit.log(user_id=user_id, action="workflow_step", workflow_type=record["type"], tier=record["model_tier"], status=502, error=str(exc))
        raise HTTPException(502, f"Workflow step failed: {exc}")


@app.delete("/api/v1/workflows/{wf_id}")
async def cancel_workflow(wf_id: str, user: dict = Depends(auth.require_member)):
    wf_store.cancel(wf_id, user["sub"])
    return {"status": "cancelled", "id": wf_id}


# ── Sessions ───────────────────────────────────────────────────────────────────

def _session_summary(rec: "session_store.SessionRecord") -> dict:
    return {
        "session_id":    rec.session_id,
        "title":         rec.title,
        "created_at":    rec.created_at,
        "last_active":   rec.last_active,
        "message_count": len(rec.messages),
    }


@app.post("/api/v1/sessions")
async def create_or_resume_session(
    req:  SessionCreateRequest,
    user: dict = Depends(auth.require_member),
):
    user_id = user["sub"]
    if req.resume:
        rec = session_store.get_or_create_default(user_id)
        status_code = 200 if rec.messages else 201
    else:
        rec = session_store.create_session(user_id)
        status_code = 201

    from fastapi.responses import JSONResponse
    return JSONResponse(content=_session_summary(rec), status_code=status_code)


@app.get("/api/v1/sessions")
async def list_sessions(user: dict = Depends(auth.require_member)):
    records = session_store.list_user_sessions(user["sub"])
    return [_session_summary(r) for r in records]


@app.get("/api/v1/sessions/{session_id}")
async def get_session(session_id: str, user: dict = Depends(auth.require_member)):
    rec = session_store.get_session(session_id, user["sub"])
    if not rec:
        raise HTTPException(404, "Session not found")
    return rec.model_dump()


@app.post("/api/v1/sessions/{session_id}/message")
async def session_message(
    session_id: str,
    req:        SessionMessageRequest,
    request:    Request,
    user:       dict = Depends(auth.require_member),
):
    user_id = user["sub"]
    rec = session_store.get_session(session_id, user_id)
    if not rec:
        raise HTTPException(404, "Session not found")

    if req.model_tier not in {"auto", "fast", "medium", "strong"}:
        raise HTTPException(422, "model_tier must be one of: auto, fast, medium, strong")

    user_profile = _load_user_profile(user)

    if req.model_tier == "auto":
        routed_tier, _ = agents.classify_request([{"role": "user", "content": req.content}])
    else:
        routed_tier = req.model_tier

    rate_limit.apply_user_limit(user_id, routed_tier, user.get("tier", "free"))
    usage.check(user, "turn")

    session_store.append_message(session_id, user_id, "user", req.content)

    history = [{"role": m.role, "content": m.content} for m in rec.messages]
    history.append({"role": "user", "content": req.content})

    system_prompt = build_session_prompt(user_profile, model_tier=routed_tier, question=req.content)
    audit.log(user_id=user_id, action="session_message", tier=routed_tier, status=0)

    chat_history = await _resolve_tools(history, system_prompt, routed_tier, user_profile)

    async def _stream():
        assistant_chunks: list[str] = []
        sink: dict = {}
        t0, status = time.monotonic(), 499
        try:
            async for chunk in llm.stream_chat(chat_history, system_prompt, model_tier=routed_tier, user=user_profile, sink=sink):
                assistant_chunks.append(chunk)
                yield f"data: {json.dumps(chunk)}\n\n"
            full_response = "".join(assistant_chunks)
            session_store.append_message(session_id, user_id, "assistant", full_response)
            status = 200
            yield "data: [DONE]\n\n"
            audit.log(user_id=user_id, action="session_message", tier=routed_tier, status=200)
            await transcripts.record(
                messages=chat_history + [{"role": "assistant", "content": full_response}],
                tier=routed_tier,
                workflow_type="session",
            )
        except Exception as exc:
            status = 500
            logger.error("session stream error user=%s session=%s: %s", user_id, session_id, exc)
            audit.log(user_id=user_id, action="session_message", tier=routed_tier, status=500, error=str(exc))
            yield f"data: {json.dumps('[RaBbLE: all providers unreachable — ' + str(exc) + ']')}\n\n"
            yield "data: [DONE]\n\n"
        finally:
            usage.record(user, "turn", workflow="session", status=status, ms=(time.monotonic() - t0) * 1000, **sink)

    return StreamingResponse(_stream(), media_type="text/event-stream")
