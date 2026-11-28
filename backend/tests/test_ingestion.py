"""Large-file path: resumable chunked uploads, background ingestion, DuckDB datasets."""
from __future__ import annotations

import csv
import io
import random

from app.jobs import drain


def make_csv(rows: int) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["order_id", "order_date", "region", "units", "price"])
    rnd = random.Random(7)
    for i in range(rows):
        w.writerow([i, f"2025-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d}", rnd.choice(["West", "East", "North"]),
                    rnd.randint(1, 9), round(rnd.uniform(5, 50), 2)])
    return buf.getvalue().encode()


def test_chunked_upload_out_of_order_with_retry(client, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "upload_chunk_mb", 1)
    sid = client.post("/api/sessions", json={}).json()["id"]
    data = make_csv(120_000)  # ~3.5 MB -> 4 chunks of 1 MB
    start = client.post(f"/api/sessions/{sid}/uploads", json={"filename": "orders.csv", "size": len(data)}).json()
    size, n = start["chunk_size"], start["chunks"]
    assert n == (len(data) + size - 1) // size >= 3
    order = list(range(n))[::-1]
    for i in order:  # reverse order
        r = client.put(f"/api/uploads/{start['upload_id']}/chunks/{i}", content=data[i * size:(i + 1) * size])
        assert r.status_code == 200, r.text
    # re-sending a chunk is idempotent
    assert client.put(f"/api/uploads/{start['upload_id']}/chunks/0", content=data[:size]).json()["received"] == n
    # a truncated chunk is rejected
    assert client.put(f"/api/uploads/{start['upload_id']}/chunks/1", content=data[size:size + 10]).status_code == 400

    done = client.post(f"/api/uploads/{start['upload_id']}/complete")
    assert done.status_code == 201, done.text
    assert done.json()["status"] == "queued" and done.json()["size"] == len(data)
    drain()
    f = client.get(f"/api/sessions/{sid}/files").json()[0]
    assert f["status"] == "ready", f
    assert f["datasets"] == [{"table": "orders", "rows": 120_000, "columns": 5, "sheet": None}]
    dl = client.get(f"/api/files/{f['id']}/download")
    assert dl.content == data


def test_incomplete_upload_cannot_complete(client):
    sid = client.post("/api/sessions", json={}).json()["id"]
    start = client.post(f"/api/sessions/{sid}/uploads", json={"filename": "big.csv", "size": 20 * 1024 * 1024}).json()
    r = client.post(f"/api/uploads/{start['upload_id']}/complete")
    assert r.status_code == 400 and "Missing chunks" in r.text


def test_upload_limits(client):
    sid = client.post("/api/sessions", json={}).json()["id"]
    r = client.post(f"/api/sessions/{sid}/uploads", json={"filename": "huge.csv", "size": 10 * 1024 ** 4})
    assert r.status_code == 400 and "larger than" in r.text
    r = client.post(f"/api/sessions/{sid}/uploads", json={"filename": "virus.exe", "size": 10})
    assert r.status_code == 400


def test_xlsx_template_is_also_a_dataset(client, sample_templates):
    sid = client.post("/api/sessions", json={}).json()["id"]
    path = sample_templates / "sales_report_template.xlsx"
    client.post(f"/api/sessions/{sid}/files", files=[("files", (path.name, path.read_bytes()))])
    drain()
    f = client.get(f"/api/sessions/{sid}/files").json()[0]
    assert f["status"] == "ready" and f["summary"]["sheets"] == 1  # layout analysis kept
    assert f["datasets"][0]["table"] == "sales_report_template" and f["datasets"][0]["rows"] == 3
