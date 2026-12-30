"""Test reading every page of an endpoint."""

from __future__ import annotations

import json
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from tap_meltano_cloud.tap import TapMeltanoCloud


@pytest.mark.parametrize("ignores_size", [True, False], ids=["api-ignores-size", "api-pages"])
@pytest.mark.parametrize("total", [0, 50, 51, 120])
def test_pipelines_read_once(total: int, *, ignores_size: bool, capsys: pytest.CaptureFixture[str]) -> None:
    """Read each pipeline and its jobs once, whether or not the API respects the page size."""
    ids = [f"pipeline-{i}" for i in range(total)]
    requests: Counter[str] = Counter()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            url = urlparse(self.path)
            requests[url.path] += 1
            if url.path != "/workspaces/workspace/pipelines":
                self.send_response(204 if url.path.endswith("/metrics") else 200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                if not url.path.endswith("/metrics"):
                    self.wfile.write(b'{"page": {"number": 0, "totalPages": 0}}')
                return

            query = parse_qs(url.query)
            size, number = int(query["size"][0]), int(query.get("page", ["0"])[0])
            total_pages = -(-total // size)
            page_ids = ids if ignores_size else ids[number * size : (number + 1) * size]
            body: dict[str, Any] = {
                "_links": {},
                "page": {"size": size, "totalElements": total, "totalPages": total_pages, "number": number},
            }
            if page_ids:
                body["_embedded"] = {"pipelines": [{"id": pipeline_id} for pipeline_id in page_ids]}
            if number + 1 < total_pages:
                href = f"http://{self.headers['Host']}{url.path}?page={number + 1}&size={size}"
                body["_links"]["next"] = {"href": href}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        tap = TapMeltanoCloud(
            config={
                "auth_token": "token",
                "api_url": f"http://127.0.0.1:{server.server_port}",
                "workspace_ids": ["workspace"],
            },
        )
        tap.streams["pipelines"].sync()
    finally:
        server.shutdown()
        server.server_close()

    messages = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    records = [m["record"]["id"] for m in messages if m["type"] == "RECORD" and m["stream"] == "pipelines"]
    assert records == ids

    pages = 1 if ignores_size else max(1, -(-total // 50))
    assert requests.pop("/workspaces/workspace/pipelines") == pages
    assert requests == {f"/pipelines/{i}/{child}": 1 for i in ids for child in ("jobs", "metrics")}
