"""/api/v1/devices: a signed-in member mints, lists and revokes device keys for their Pockets. Rules: devices.py."""

import hmac
import logging
import os

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

import audit
import auth
import devices
import rate_limit
import upstream_auth
from auth_routes import _require_durable

logger = logging.getLogger("rabble.devices")
router = APIRouter(prefix="/api/v1/devices")


class DeviceRequest(BaseModel):
    label: str = Field(min_length=1, max_length=40)


class VerifyRequest(BaseModel):
    key: str = Field(min_length=1, max_length=200)


VERIFY_WINDOW_S = 60          # seconds
VERIFY_MAX_PER_WINDOW = 600   # calls per window across every caller: a local node asks once per cache miss


@router.post("/verify")
async def verify_device_key(body: VerifyRequest, authorization: str = Header(default="")):
    """A local sCoRE node asks: whose device key is this? (upstream_auth.py is the asking side.)

    Answers {id, name, handle, tier, device_id} for a live device key, 404 for any other key. The caller
    proves itself with SCORE_VERIFY_SECRET (at least 32 chars; unset or shorter = the endpoint refuses
    everyone, 403). Only device keys (rbdv_) are answered; this never confirms an account key or a password."""
    secret = os.getenv("SCORE_VERIFY_SECRET", "").strip()
    presented = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    if len(secret) < upstream_auth.MIN_SECRET or not hmac.compare_digest(presented.encode(), secret.encode()):
        raise HTTPException(403, "verify refused")
    rate_limit.apply_limit("device-verify", VERIFY_WINDOW_S, VERIFY_MAX_PER_WINDOW, "device verify")
    owner = devices.resolve_local(body.key.strip())
    if not owner:
        raise HTTPException(404, "not a valid device key")
    return owner


async def _owner(user: dict = Depends(auth.require_member)) -> dict:
    if user.get("device_id") or user.get("sub") == "pocket":
        raise HTTPException(403, "A device key cannot manage devices; sign in as the member.")
    return user


@router.post("", status_code=201)
async def create_device(body: DeviceRequest, user: dict = Depends(_owner)):
    _require_durable()
    uid = user["sub"]
    label = body.label.strip()
    if not label:
        raise HTTPException(422, "label must not be blank")
    rate_limit.apply_limit(f"device-mint:{uid}", 3600, 10, "device mint")
    made = devices.create(uid, label)
    if not made:
        raise HTTPException(409, f"Device limit reached ({devices.limit()} active). Revoke one to pair another.")
    audit.log(uid, "device.create", 201, tier=user.get("tier"), resource_id=made["id"])
    return {"id": made["id"], "label": made["label"], "key": made["key"], "created_at": made["created_at"]}


@router.get("")
async def list_devices(user: dict = Depends(_owner)):
    return {"devices": devices.list_for(user["sub"]),
            "limit": None if devices.is_exempt(user["sub"]) else devices.limit()}   # null = no limit (admin)


@router.patch("/{device_id}")
async def rename_device(device_id: str, body: DeviceRequest, user: dict = Depends(_owner)):
    _require_durable()
    if not devices.rename(user["sub"], device_id, body.label):
        raise HTTPException(404, "No such device")
    audit.log(user["sub"], "device.rename", 200, tier=user.get("tier"), resource_id=device_id)
    return {"id": device_id, "label": " ".join(body.label.split())[:40]}


class ReportRequest(BaseModel):
    fw: str = Field(default="", max_length=40)


@router.post("/{device_id}/report")
async def report_device(device_id: str, body: ReportRequest, user: dict = Depends(_owner)):
    """The signed-in member's computer speaks for a Pocket on its USB cable: it is present, and this is its firmware."""
    _require_durable()
    rate_limit.apply_limit(f"device-report:{user['sub']}", 3600, 120, "device report")
    if not devices.report(user["sub"], device_id, body.fw):
        raise HTTPException(404, "No such device")
    return {"id": device_id, "ok": True}


@router.delete("/{device_id}")
async def revoke_device(device_id: str, user: dict = Depends(_owner)):
    _require_durable()
    if not devices.revoke(user["sub"], device_id):
        raise HTTPException(404, "No such device")
    audit.log(user["sub"], "device.revoke", 200, tier=user.get("tier"), resource_id=device_id)
    return {"id": device_id, "revoked": True}
