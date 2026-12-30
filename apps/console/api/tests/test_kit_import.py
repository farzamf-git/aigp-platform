"""Build > From S3: the API checks every kit file against the manifest sha256 before it copies anything."""
from __future__ import annotations

import hashlib
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from aigp_console_api.native_routes import native_router
from aigp_console_api.providers.aws.native_bundle import NativeBundleStore
from aigp_console_api.state import ConsoleState
from apps.console.api.tests.support.kit_bucket import FakeKitBucket
from tests.support.live_values import require_live_files

require_live_files()  # demo.toml (via test_native_settings): absent from the public export
from apps.console.api.tests.test_native_journey import BUILDER, UC  # noqa: E402

FOLDER = "kits/simple-rag/abc/"
FILES = {"simple-rag.yaml": b"Resources: {}\n", "parameters/demo.json": b"[]", "simple-rag.zip": b"PK",
         "docs/office-hours.md": b"# Hours\n"}


def test_a_kit_file_whose_digest_differs_from_the_manifest_is_refused(monkeypatch):
    monkeypatch.setenv("AIGP_CONSOLE_AUTH_MODE", "development")
    manifest = {"files": [{"path": path, "sha256": hashlib.sha256(body).hexdigest()} for path, body in FILES.items()]}
    s3 = FakeKitBucket({FOLDER + path: body for path, body in FILES.items()} | {
        FOLDER + "manifest.json": json.dumps(manifest).encode()})
    app = FastAPI()
    app.include_router(native_router(ConsoleState(), None, bundles=NativeBundleStore(bucket="bundles", region="us-west-2",
                                                                                     client=s3)))
    http, body = TestClient(app), {"use_case_ref": UC, "uri": f"s3://bundles/{FOLDER}"}

    read = http.post("/v1/build/native/kit-import", json=body, headers=BUILDER)
    assert read.status_code == 200, read.text
    assert read.json()["template_text"] == "Resources: {}\n"
    assert s3.objects[read.json()["bundle"]["code_key"]] == b"PK"

    s3.objects[FOLDER + "simple-rag.zip"] = b"PK tampered"
    before = set(s3.objects)
    refused = http.post("/v1/build/native/kit-import", json=body, headers=BUILDER)
    assert refused.status_code == 422
    assert "simple-rag.zip differs from the manifest" in refused.json()["detail"]
    assert set(s3.objects) == before  # nothing copied
