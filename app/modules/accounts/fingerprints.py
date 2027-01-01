"""Pinned ModelTrace scoring. Network updates only replace data, never Python code."""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Literal

import aiohttp
from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy import func, select

from app.core.auth.dashboard_access import Permission
from app.core.auth.dependencies import require_dashboard_permission
from app.core.auth.refresh import RefreshError
from app.core.config.settings import get_settings
from app.core.exceptions import DashboardConflictError, DashboardUpstreamError
from app.core.openai.model_registry import get_model_registry
from app.core.utils.time import utcnow
from app.db.models import AccountFingerprint as Record
from app.dependencies import AccountsContext, get_accounts_context
from app.modules.accounts.modeltrace import REVISION
from app.modules.accounts.probe_sender import FingerprintSample
from app.modules.shared.schemas import DashboardModel

router = APIRouter()
read = Depends(require_dashboard_permission(Permission.ACCOUNTS_READ))
write = Depends(require_dashboard_permission(Permission.ACCOUNTS_WRITE))
ops = Depends(require_dashboard_permission(Permission.OPS_WRITE))
BUNDLED = Path(__file__).parent / "modeltrace" / "unified_bank.json"
MAX_BYTES = 12 * 1024 * 1024
_active: set[str] = set()
_update_lock = asyncio.Lock()
_score_lock = asyncio.Lock()


class Check(DashboardModel):
    model: str = Field(max_length=100)
    effort: str = Field(max_length=20)
    include_paused: bool = False
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")


class Result(DashboardModel):
    account_id: str
    model: str
    effort: str
    revision: str
    tested_at: datetime
    status: Literal["match", "mismatch", "uncertain", "failed", "skipped", "unsupported"]
    samples: int = 0
    candidate: str | None = None
    score: float | None = None
    reason: str | None = None


def directory() -> Path:
    return get_settings().data_dir / "modeltrace"


def current() -> str:
    marker = directory() / "current"
    if marker.exists():
        value = marker.read_text().strip()
        if re.fullmatch("[0-9a-f]{40}", value) and (directory() / value).is_file():
            return value
    return REVISION


@lru_cache(maxsize=3)
def bank(revision: str) -> dict:
    path = BUNDLED if revision == REVISION else directory() / revision
    return json.loads(path.read_bytes())


def model_options(data: dict) -> dict[str, list[str]]:
    models = get_model_registry().get_models_with_fallback()
    supported = {row["id"] for row in data["models"] if row["id"].startswith("gpt-")}

    def rank(slug: str) -> tuple:
        numbers = tuple(int(x) for x in re.findall(r"\d+", slug))
        return numbers, {"astra": 4, "sol": 3, "terra": 2, "luna": 1}.get(slug.split("-")[-1], 0), slug

    return {
        key: [level.effort for level in models[key].supported_reasoning_levels]
        for key in sorted(supported.intersection(models), key=rank, reverse=True)
        if models[key].supported_reasoning_levels
    }


@router.get("/fingerprints/options", dependencies=[read])
async def options():
    revision = current()
    data = await asyncio.to_thread(bank, revision)
    return {
        "revision": revision,
        "models": model_options(data),
        "builtAt": data.get("built_at"),
        "references": [row["id"] for row in data["models"] if row["id"].startswith("gpt-")],
    }


async def download(url: str, limit: int) -> bytes:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45)) as session:
        async with session.get(url, allow_redirects=False) as response:
            if response.status != 200:
                raise ValueError("download")
            buf = bytearray()
            async for part in response.content.iter_chunked(65536):
                buf.extend(part)
                if len(buf) > limit:
                    raise ValueError("size")
            return bytes(buf)


def install(raw: bytes, sha: str) -> None:
    from app.modules.accounts.modeltrace.fingerprint import analyze_outputs

    data = json.loads(raw)
    if data["schema"] != bank(REVISION)["schema"] or not data["v6_portable"] or not model_options(data):
        raise ValueError("incompatible")
    ids = [row["id"] for row in data["models"]]
    if len(set(ids)) != len(ids) or not 2 <= len(ids) <= 256:
        raise ValueError("invalid references")
    example = [{"text": " ".join(str(i) for i in range(1, 321))}]
    for count in (1, 3):
        result = analyze_outputs(example * count, data)
        if not 0 <= result["probability"] <= 1 or result["prediction"] not in ids:
            raise ValueError("invalid prediction")
    target = directory()
    target.mkdir(parents=True, exist_ok=True)
    for name, content in ((sha, raw), ("current", sha.encode())):
        with tempfile.NamedTemporaryFile(dir=target, delete=False) as f:
            f.write(content)
        os.replace(f.name, target / name)


@router.post("/fingerprints/update", dependencies=[ops])
async def update_bank():
    async with _update_lock:
        try:
            meta = await download("https://api.github.com/repos/xqy2006/ModelTrace/commits/main", 2_000_000)
            sha = json.loads(meta)["sha"]
            if not re.fullmatch("[0-9a-f]{40}", sha):
                raise ValueError("revision")
            if sha != current():
                raw = await download(
                    f"https://raw.githubusercontent.com/xqy2006/ModelTrace/{sha}/data/unified_bank.json", MAX_BYTES
                )
                async with _score_lock:
                    await asyncio.to_thread(install, raw, sha)
        except Exception as exc:
            raise DashboardUpstreamError(
                "Reference update failed. Previous bank retained.", code="fingerprint_update_failed"
            ) from exc
        return await options()


@router.get("/fingerprints/latest", dependencies=[read])
async def latest(context: AccountsContext = Depends(get_accounts_context)) -> list[Result]:
    rank = func.row_number().over(partition_by=Record.account_id, order_by=Record.tested_at.desc()).label("n")
    rows = select(Record.result, rank).subquery()
    values = await context.session.scalars(select(rows.c.result).where(rows.c.n == 1))
    return [Result.model_validate_json(value) for value in values]


@router.get("/{account_id}/fingerprints", dependencies=[read])
async def history(account_id: str, context: AccountsContext = Depends(get_accounts_context)) -> list[Result]:
    values = await context.session.scalars(
        select(Record.result)
        .where(Record.account_id == account_id, Record.tested_at >= utcnow() - timedelta(days=30))
        .order_by(Record.tested_at.desc())
    )
    return [Result.model_validate_json(value) for value in values]


async def run_check(context: AccountsContext, account_id: str, body: Check, data: dict) -> Result:
    from app.modules.accounts.modeltrace.fingerprint import analyze_outputs, generate_challenges

    result = Result(
        account_id=account_id,
        model=body.model,
        effort=body.effort,
        revision=body.revision,
        status="uncertain",
        tested_at=utcnow(),
    )
    outputs = []
    for challenge in generate_challenges():
        sample = FingerprintSample(challenge["prompt"], body.effort)
        try:
            reason = await context.service.fingerprint_sample(account_id, body.model, sample, body.include_paused)
        except RefreshError:
            reason = "reauth_required"
        if reason:
            result.reason = reason
            if reason == "unsupported":
                result.status = "unsupported"
            elif reason in {
                "usage_limit",
                "missing",
                "paused",
                "deactivated",
                "rate_limited",
                "quota_exceeded",
                "reauth_required",
            }:
                result.status = "skipped"
            else:
                result.status = "failed"
            return result
        outputs.append({"text": sample.text, "expected_count": challenge["expected_count"]})
        result.samples = len(outputs)
        if result.samples == 2:
            continue
        try:
            async with _score_lock:
                decision = await asyncio.to_thread(analyze_outputs, outputs, data)
        except ValueError:
            result.reason = "invalid_sample"
            continue
        result.candidate = decision["prediction"]
        result.score = decision["probability"]
        result.reason = decision["reject_reason"]
        if decision["used_outputs"] != len(outputs):
            result.reason = "invalid_sample"
            continue
        if decision["accepted_model"]:
            result.status = "match" if decision["accepted_model"] == body.model else "mismatch"
            break
    return result


@router.post("/{account_id}/fingerprints", dependencies=[write])
async def check(account_id: str, body: Check, context: AccountsContext = Depends(get_accounts_context)) -> Result:
    if account_id in _active:
        raise DashboardConflictError("Fingerprint check already running", code="fingerprint_busy")
    _active.add(account_id)
    try:
        if body.revision != current() and not (directory() / body.revision).is_file() and body.revision != REVISION:
            raise DashboardConflictError("Refresh the reference list", code="bank_changed")
        data = await asyncio.to_thread(bank, body.revision)
        if body.effort not in model_options(data).get(body.model, []):
            raise DashboardConflictError("Unsupported model or effort", code="unsupported_fingerprint_model")
        result = await run_check(context, account_id, body, data)
        if result.status in {"match", "mismatch", "uncertain"}:
            context.session.add(
                Record(account_id=account_id, tested_at=result.tested_at, result=result.model_dump_json())
            )
            await context.session.commit()
        return result
    finally:
        _active.discard(account_id)
