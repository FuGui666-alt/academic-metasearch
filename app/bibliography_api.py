"""Bounded JSON transport for bibliography operations; never reads user paths."""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from .bibliography import BibliographyError, export_bibliography, import_bibliography

router = APIRouter(prefix="/api/bibliography")
# JSON escaping can inflate 1 MiB of UTF-8 input. Core limits still apply after decode.
MAX_REQUEST_BYTES = 8 * 1024 * 1024


async def _payload(request: Request) -> dict:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise HTTPException(415, "请发送 application/json")
    length = request.headers.get("content-length")
    if length is not None:
        try:
            size = int(length)
        except ValueError as exc:
            raise HTTPException(400, "Content-Length 格式不正确") from exc
        if size < 0:
            raise HTTPException(400, "Content-Length 格式不正确")
        if size > MAX_REQUEST_BYTES:
            raise HTTPException(413, "请求体超过 8 MiB")
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > MAX_REQUEST_BYTES:
            raise HTTPException(413, "请求体超过 8 MiB")
        chunks.extend(chunk)
    try:
        value = json.loads(chunks.decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise HTTPException(400, "请求体必须是有效 UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise HTTPException(422, "请求体必须是 JSON 对象")
    return value


@router.post("/import")
async def import_records(request: Request):
    payload = await _payload(request)
    if not isinstance(payload.get("text"), str):
        raise HTTPException(422, "text 必须是题录文本字符串")
    fmt = payload.get("format", "auto")
    if not isinstance(fmt, str):
        raise HTTPException(422, "format 必须是字符串")
    try:
        return await run_in_threadpool(import_bibliography, payload["text"], fmt)
    except BibliographyError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/export")
async def export_records(request: Request):
    payload = await _payload(request)
    if not isinstance(payload.get("records"), list):
        raise HTTPException(422, "records 必须是题录数组")
    fmt = payload.get("format", "bibtex")
    if not isinstance(fmt, str):
        raise HTTPException(422, "format 必须是字符串")
    try:
        return await run_in_threadpool(export_bibliography, payload["records"], fmt)
    except BibliographyError as exc:
        raise HTTPException(422, str(exc)) from exc
