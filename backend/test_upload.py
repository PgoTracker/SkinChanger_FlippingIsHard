import asyncio
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from PIL import Image
import app
import store

SID = "76561197960287930"


class UploadTests(unittest.TestCase):
    def test_form(self):
        client = TestClient(app.app)
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.get("/static/studio.js").status_code, 200)
        self.assertEqual(client.get("/api/resolve?value=https://invalid.example/foo").status_code, 422)
        url = "/api/asset/skin?steamid=" + SID
        self.assertEqual(client.delete(url).status_code, 405)
        self.assertEqual(client.put("/api/asset/skin?steamid=123", content=b"x").status_code, 422)
        buf = io.BytesIO()
        Image.new("RGBA", (4, 4)).save(buf, format="PNG")
        with tempfile.TemporaryDirectory() as temp, patch.object(app, "_store", store.LocalStore(Path(temp))), patch.object(
                app, "resolve", AsyncMock(return_value={"steamid": SID, "display": "Player"})):
            app.last_write.clear()
            self.assertEqual(client.put(url, content=b"not a png").status_code, 400)
            app.last_write.clear()
            self.assertEqual(client.put(url, content=buf.getvalue()).status_code, 200)
            self.assertIn(SID + "\tplayer\t", client.get("/api/manifest.tsv").text)
            self.assertEqual(client.get("/asset/" + SID + "/skin").content, buf.getvalue())
            self.assertEqual(client.put(url, content=buf.getvalue()).status_code, 429)
            self.assertEqual(client.get("/api/resolve?value=" + SID).json()["assets"], ["skin"])

    def test_github_transaction(self):
        heads = []
        def handler(req):
            path = req.url.path
            if path.endswith("/commits/main"):
                return httpx.Response(200, json={"sha": str(len(heads)), "commit": {"tree": {"sha": "base"}}})
            if path.endswith("/contents/index.json"):
                self.assertEqual(req.url.params["ref"], str(len(heads)))
                return httpx.Response(200, json={})
            body = json.loads(req.content)
            if path.endswith("/trees"):
                self.assertEqual([x["path"] for x in body["tree"]],
                                 ["asset/" + SID + "/skin", "index.json", "api/manifest.tsv"])
            if req.method == "PATCH":
                self.assertFalse(body["force"])
                heads.append(body)
                return httpx.Response(409 if len(heads) == 1 else 200)
            return httpx.Response(201, json={"sha": "updated"})
        cls = httpx.AsyncClient
        with patch.object(httpx, "AsyncClient", lambda **kw: cls(transport=httpx.MockTransport(handler), **kw)):
            asyncio.run(store.GitHubStore("PgoTracker/charm-skins-data", "test").publish(
                SID, "skin", b"data", lambda index: True))
        self.assertEqual(len(heads), 2)


if __name__ == "__main__":
    unittest.main()
