import tempfile
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from emg_receiver.web.static_files import RevalidatingStaticFiles


def test_module_cache_revalidates_unchanged_and_changed_files():
    with tempfile.TemporaryDirectory() as directory:
        module = Path(directory) / "module.js"
        module.write_text("export const channels = ['ACC', 'EXG'];\n", encoding="utf-8")
        app = FastAPI()
        app.mount("/static", RevalidatingStaticFiles(directory=directory))
        with TestClient(app) as client:
            original = client.get("/static/module.js")
            assert original.status_code == 200
            assert original.headers["cache-control"] == "no-cache"
            cached_etag = original.headers["etag"]

            unchanged = client.get("/static/module.js", headers={"If-None-Match": cached_etag})
            assert unchanged.status_code == 304
            assert unchanged.headers["cache-control"] == "no-cache"

            module.write_text("export const channels = ['EXG'];\n", encoding="utf-8")
            updated = client.get("/static/module.js", headers={"If-None-Match": cached_etag})
            assert updated.status_code == 200
            assert updated.text == "export const channels = ['EXG'];\n"
            assert updated.headers["cache-control"] == "no-cache"
            assert updated.headers["etag"] != cached_etag
