"""Steam profile upload service for PgoTracker/charm-skins-data."""
import asyncio
import hashlib
import io
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image

load_dotenv()
import os
import re
from xml.etree import ElementTree
import store

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

static = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=static), name="static")
_store = store.get_store()
writing = asyncio.Lock()
last_write = {}


@app.middleware("http")
async def headers(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' blob:; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")
    return response


@app.exception_handler(httpx.HTTPError)
async def upstream_error(request, exc):
    return JSONResponse({"detail": "The remote service could not complete this request. Please try again."}, 502)


@app.get("/")
async def home():
    return FileResponse(static / "index.html")


@app.get("/healthz")
async def health():
    return {"ok": True, "store": "github" if isinstance(_store, store.GitHubStore) else "local"}


async def resolve(value):
    # Construct the URL ourselves. A submitted URL never controls the host.
    value = value.strip()
    match = re.fullmatch(r"(?:(?:https?://)?(?:www\.)?steamcommunity\.com/(profiles|id)/)?([a-zA-Z0-9_-]{1,64})/?(?:[?#].*)?", value)
    if not match:
        raise HTTPException(422, "Enter a Steam profile URL, SteamID64 or vanity name.")
    mode, key = match.groups()
    mode = mode or ("profiles" if key.isdigit() else "id")
    if mode == "profiles" and not re.fullmatch("[0-9]{17}", key):
        raise HTTPException(422, "A SteamID64 has 17 digits.")
    async with httpx.AsyncClient(timeout=12) as client:
        response = await client.get(f"https://steamcommunity.com/{mode}/{key}/?xml=1")
        response.raise_for_status()
    try:
        xml = ElementTree.fromstring(response.content)
        sid = xml.findtext("steamID64", "").strip()
        display = " ".join(xml.findtext("steamID", "").split())
        if (xml.tag != "profile" or not re.fullmatch("[0-9]{17}", sid)
                or not display or (mode == "profiles" and sid != key)):
            raise ValueError()
    except (ElementTree.ParseError, ValueError):
        raise HTTPException(422, "Steam could not confirm this profile. Check the URL or try the SteamID64.")
    return {"steamid": sid, "display": display}


@app.get("/api/resolve")
async def lookup(value: str):
    identity = await resolve(value)
    record = (await _store.load_index()).get(identity["steamid"], {})
    return {**identity, "assets": list(record.get("assets", {}))}


@app.get("/api/manifest.tsv")
async def manifest():
    return PlainTextResponse(store.build_manifest_tsv(await _store.load_index()))


@app.get("/api/manifest")
async def records():
    return {"version": 1, "entries": list((await _store.load_index()).values())}


@app.get("/asset/{sid}/{kind}")
async def asset(sid: str, kind: str):
    from fastapi import Response
    if len(sid) != 17 or not sid.isascii() or not sid.isdecimal() or kind not in store.KINDS:
        raise HTTPException(404)
    data = await _store.get_blob(sid, kind)
    if not data:
        raise HTTPException(404)
    return Response(data, media_type="application/octet-stream")


def validate(kind, data):
    if kind == "charm":
        if not data.startswith(b"UnityFS\x00") or len(data) < 32:
            raise HTTPException(400, "Choose a UnityFS hatbundle.")
        return
    try:
        with Image.open(io.BytesIO(data), formats=["PNG"]) as im:
            if max(im.size) > 4096 or data[28] != 0 or im.is_animated:
                raise ValueError()
            im.verify()
        with Image.open(io.BytesIO(data), formats=["PNG"]) as im:
            im.load()
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError, IndexError):
        raise HTTPException(400, "Choose a non-interlaced, still PNG up to 4096 x 4096.")


@app.put("/api/asset/{kind}")
async def change(kind: str, steamid: str, request: Request):
    host = os.getenv("RENDER_EXTERNAL_HOSTNAME")
    if host and request.headers.get("origin") != "https://" + host:
        raise HTTPException(403, "Use the official upload page.")
    if not re.fullmatch("[0-9]{17}", steamid):
        raise HTTPException(422, "Check the SteamID64.")
    sid = steamid
    if kind not in store.KINDS:
        raise HTTPException(400, "Unknown asset type.")
    if writing.locked() or time.monotonic() - last_write.get(sid, -100) < 3:
        raise HTTPException(429, "Another upload is finishing. Try again in a few seconds.")
    async with writing:
        identity = await resolve(sid)
        display = identity["display"]
        name = display.lower()
        now = time.monotonic()
        for key in list(last_write):
            if last_write[key] < now - 10:
                del last_write[key]
        last_write[sid] = now
        limit = (25 if kind == "charm" else 16) * 1024 * 1024
        buf = bytearray()
        async with asyncio.timeout(60):
            async for chunk in request.stream():
                if len(buf) + len(chunk) > limit:
                    raise HTTPException(413, "File too large.")
                buf.extend(chunk)
        data = bytes(buf)
        del buf
        await asyncio.to_thread(validate, kind, data)
        digest = hashlib.sha256(data).hexdigest()
        def update(index):
            if any(k != sid and r["name"].casefold() == name.casefold() for k, r in index.items()):
                raise HTTPException(409, "This Steam name already has a different owner. Use a unique Steam name.")
            record = index.setdefault(sid, {"steamid": sid, "assets": {}})
            if record.get("display") == display and record["assets"].get(kind, {}).get("hash") == digest:
                return False
            record.update(name=name, display=display)
            record["assets"][kind] = {"hash": digest}
            return True

        if isinstance(_store, store.GitHubStore):
            await _store.publish(sid, kind, data, update)
        else:
            index = await _store.load_index()
            if update(index):
                await _store.put_blob(sid, kind, data)
                await _store.save_index(index)
        return {"ok": True, "kind": kind}
