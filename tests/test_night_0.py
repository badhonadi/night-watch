from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx

from app.main import create_app


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "Night_Watch_Night_0.json"


def _assert_matches_expected(actual: dict[str, Any], expected: dict[str, Any]) -> None:
    assert actual["decision"] == expected["decision"]
    assert actual["reason_codes"] == expected["reason_codes"]
    assert actual["matched_rules"] == expected["matched_rules"]
    assert actual["actions"] == expected["actions"]

    if "balance_after" in expected:
        assert actual.get("balance_after") == expected["balance_after"]
    else:
        assert "balance_after" not in actual or actual["balance_after"] is None

    if "facts" in expected:
        assert actual.get("facts") == expected["facts"]

    if "explanation" in expected:
        assert isinstance(actual.get("explanation"), str) and len(actual["explanation"]) > 0


def test_night_0_full_replay() -> None:
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    deliveries = data["deliveries"]

    async def _run() -> None:
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json() == {"status": "ok"}

            i = 0
            while i < len(deliveries):
                d = deliveries[i]
                if d.get("wave") == "ooo":
                    block_id = d.get("block")
                    ooo_group = []
                    while i < len(deliveries) and deliveries[i].get("wave") == "ooo" and deliveries[i].get("block") == block_id:
                        ooo_group.append(deliveries[i])
                        i += 1

                    # Send in reverse order (as specified by waves: order [4, 3])
                    # Note: Night_Watch_Night_0.json lists deliveries in seq order (3 then 4)
                    # or in delivery order; let's send in the wave's order [4, 3] concurrently!
                    by_seq = {item["event"]["seq"]: item for item in ooo_group}
                    order = [4, 3] if 4 in by_seq and 3 in by_seq else [item["event"]["seq"] for item in ooo_group]

                    async def _send_delayed(item: dict[str, Any], delay: float) -> tuple[dict[str, Any], httpx.Response]:
                        if delay > 0:
                            await asyncio.sleep(delay)
                        resp = await client.post("/decide", json=item["event"])
                        return item, resp

                    tasks = [
                        _send_delayed(by_seq[seq_num], idx * 0.05)
                        for idx, seq_num in enumerate(order)
                    ]
                    results = await asyncio.gather(*tasks)
                    for item, resp in results:
                        assert resp.status_code == item["status"]
                        _assert_matches_expected(resp.json(), item["body"])
                else:
                    resp = await client.post("/decide", json=d["event"])
                    assert resp.status_code == d["status"]
                    _assert_matches_expected(resp.json(), d["body"])
                    i += 1

    asyncio.run(_run())
