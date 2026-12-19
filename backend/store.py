"""
Storage backends for the Charm & Skin Replacer service.

Two interchangeable stores, selected by environment:

  * LocalStore  — files on disk. Used for local development/testing.
  * GitHubStore — a GitHub repository via the Git Data API. Used in production: the repo
                  is free, has no card requirement, and is served through GitHub's CDN
                  (raw.githubusercontent.com), so the mod downloads straight from GitHub and
                  the upload app never has to stay awake to serve reads.

Both expose the same async interface used by app.py. Layout (identical in both):

    index.json                 # {"<steamid>": {steamid, name, display, assets: {...}}}
    api/manifest.tsv           # generated; consumed by the mod
    asset/<steamid>/<kind>     # raw asset bytes (kind ∈ skin|emission|charm), no extension

The asset path matches the URL scheme the mod requests ({base}/asset/<steamid>/<kind>),
so pointing the mod's BackendBaseUrl at the repo's raw base needs no mod changes.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Optional

import httpx

KINDS = ("skin", "emission", "charm")

INDEX_PATH = "index.json"
MANIFEST_PATH = "api/manifest.tsv"


def asset_path(steamid: str, kind: str) -> str:
    return f"asset/{steamid}/{kind}"


def build_manifest_tsv(index: dict) -> str:
    """
    One line per player with assets:
        steamid \\t name \\t skin_hash \\t emission_hash \\t charm_hash
    Each hash field is the sha256 or "-" when that asset is absent.
    """
    lines = ["#steamid\tname\tskin\temission\tcharm"]
    for record in index.values():
        assets = record.get("assets", {})
        if not assets:
            continue
        lines.append(
            "\t".join(
                [
                    record.get("steamid", ""),
                    record.get("name", ""),
                    assets.get("skin", {}).get("hash", "-") if assets.get("skin") else "-",
                    assets.get("emission", {}).get("hash", "-") if assets.get("emission") else "-",
                    assets.get("charm", {}).get("hash", "-") if assets.get("charm") else "-",
                ]
            )
        )
    return "\n".join(lines) + "\n"


# ──────────────────────────────────────────────────────────────────────────────
# Local disk store
# ──────────────────────────────────────────────────────────────────────────────


class LocalStore:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def _p(self, rel: str) -> Path:
        return self.root / rel

    async def load_index(self) -> dict:
        p = self._p(INDEX_PATH)
        if not p.exists():
            return {}
        try:
            return json.loads(p.read_text("utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}

    async def save_index(self, index: dict) -> None:
        p = self._p(INDEX_PATH)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(index, ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(p)
        # Keep the static manifest in sync so the on-disk layout mirrors production.
        man = self._p(MANIFEST_PATH)
        man.parent.mkdir(parents=True, exist_ok=True)
        man.write_text(build_manifest_tsv(index), "utf-8")

    async def put_blob(self, steamid: str, kind: str, data: bytes) -> None:
        p = self._p(asset_path(steamid, kind))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    async def get_blob(self, steamid: str, kind: str) -> Optional[bytes]:
        p = self._p(asset_path(steamid, kind))
        return p.read_bytes() if p.exists() else None

    async def delete_blob(self, steamid: str, kind: str) -> None:
        try:
            self._p(asset_path(steamid, kind)).unlink()
        except FileNotFoundError:
            pass


# ──────────────────────────────────────────────────────────────────────────────
# Publish the file and both lookup tables at the same branch head.
class GitHubStore:
    def __init__(self, repo, token, branch="main"):
        self.branch = branch
        self.api = "https://api.github.com/repos/" + repo
        self.headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"}

    async def read(self, client, path, ref):
        r = await client.get(self.api + "/contents/" + path, params={"ref": ref},
                             headers={"Accept": "application/vnd.github.raw+json"})
        r.raise_for_status()
        return r.content

    async def load_index(self):
        async with httpx.AsyncClient(headers=self.headers, timeout=25) as c:
            return json.loads(await self.read(c, INDEX_PATH, self.branch))

    async def get_blob(self, steamid, kind):
        async with httpx.AsyncClient(headers=self.headers, timeout=30) as c:
            return await self.read(c, asset_path(steamid, kind), self.branch)

    async def publish(self, sid, kind, data, update):
        async with httpx.AsyncClient(headers=self.headers, timeout=45) as c:
            async def post(path, payload):
                r = await c.post(self.api + "/git/" + path, json=payload)
                r.raise_for_status()
                return r.json()["sha"]

            blob = None
            for attempt in range(3):
                r = await c.get(self.api + "/commits/" + self.branch)
                r.raise_for_status()
                head = r.json()
                index = json.loads(await self.read(c, INDEX_PATH, head["sha"]))
                changed = update(index)
                if not changed:
                    return
                if data is not None and blob is None:
                    blob = await post("blobs", {"encoding": "base64", "content": base64.b64encode(data).decode()})
                files = [{"path": asset_path(sid, kind), "sha": blob},
                         {"path": INDEX_PATH, "content": json.dumps(index, ensure_ascii=False, indent=2)},
                         {"path": MANIFEST_PATH, "content": build_manifest_tsv(index)}]
                tree = await post("trees", {"base_tree": head["commit"]["tree"]["sha"],
                                  "tree": [dict(f, mode="100644", type="blob") for f in files]})
                commit = await post("commits", {"message": ("Upload " if data else "Remove ") + kind + " for " + sid,
                                               "tree": tree, "parents": [head["sha"]]})
                r = await c.patch(self.api + "/git/refs/heads/" + self.branch, json={"sha": commit, "force": False})
                if r.status_code in (409, 422) and attempt < 2:
                    continue
                r.raise_for_status()
                return


def get_store():
    token = os.getenv("GITHUB_TOKEN", "").strip()
    repo = os.getenv("GITHUB_REPO", "").strip()
    if repo == "PgoTracker/charm-skins-data" and token:
        return GitHubStore(repo, token)
    if os.getenv("RENDER") or os.getenv("RENDER_EXTERNAL_HOSTNAME") or repo or token:
        raise RuntimeError("Configure GITHUB_REPO=PgoTracker/charm-skins-data and GITHUB_TOKEN.")
    return LocalStore(Path(os.getenv("STORAGE_DIR", "storage")).resolve())
