#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["fastmcp>=2.10", "httpx", "tzdata"]
# ///
"""Smoke test for the MCP server, run in memory against the live API.

Run:
    uv run mcp_server/test_server.py

Some checks depend on the day's real menu; assertions read the data rather
than hardcoding item names.
"""

import asyncio
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastmcp import Client  # noqa: E402

import server  # noqa: E402

COURTS = {"Earhart", "Ford", "Hillenbrand", "Wiley", "Windsor"}


def all_items(result):
    return [it for entry in result["menus"] for m in entry["meals"] for it in m["items"]]


async def expect_error(client, tool, args):
    result = await client.call_tool(tool, args, raise_on_error=False)
    assert result.is_error, f"{tool}({args}) should fail"


async def main():
    # Date resolution uses a fixed "today" (a Sunday).
    sunday = date(2026, 12, 6)
    assert server.resolve_date("today", sunday) == sunday
    assert server.resolve_date("Sunday", sunday) == sunday
    assert server.resolve_date("monday", sunday) == date(2026, 12, 7)
    assert server.resolve_date("tomorrow", sunday) == date(2026, 12, 7)
    assert server.resolve_date("2026-01-02", sunday) == date(2026, 1, 2)

    async with Client(server.mcp) as client:
        tools = {t.name: t for t in await client.list_tools()}
        assert set(tools) == {"list_locations", "get_menu", "search_menu", "whats_open"}, tools
        for t in tools.values():
            hints = t.annotations.model_dump(by_alias=True) if t.annotations else {}
            assert hints.get("readOnlyHint") or hints.get("read_only_hint"), (t.name, hints)

        locations = (await client.call_tool("list_locations", {})).data
        courts = next(c for c in locations["categories"] if c["category"] == "Dining Courts")
        assert {loc["name"] for loc in courts["locations"]} == COURTS, courts

        await expect_error(client, "get_menu", {"court": "Ford", "date": "someday"})
        await expect_error(client, "get_menu", {"court": "Nowhere Hall"})
        await expect_error(client, "search_menu", {"query": "x", "days": 8})

        # Find a day and meal that Ford actually serves (weekends and breaks vary).
        menu = None
        for day in ("today", "tomorrow", "monday"):
            menu = (await client.call_tool("get_menu", {"court": "ford", "date": day})).data
            if all_items(menu):
                break
        assert menu["menus"][0]["court"] == "Ford", "court name is matched case-insensitively"
        meal = next(m for m in menu["menus"][0]["meals"] if m["items"])
        print(f"Ford {menu['date']}: {meal['name']} {meal['hours']}, {len(meal['items'])} items")

        one = (
            await client.call_tool(
                "get_menu", {"court": "Ford", "date": menu["date"], "meal": meal["name"].upper()}
            )
        ).data
        assert [m["name"] for m in one["menus"][0]["meals"]] == [meal["name"]]

        missing = (
            await client.call_tool(
                "get_menu", {"court": "Ford", "date": menu["date"], "meal": "midnight snack"}
            )
        ).data
        assert any("no meal named" in w for w in missing["warnings"]), missing["warnings"]

        courts_menu = {"court": "courts", "date": menu["date"]}
        vegan = (await client.call_tool("get_menu", {**courts_menu, "diet": "vegan"})).data
        assert all(server.has_trait(it["traits"], "Vegan") for it in all_items(vegan))
        no_gluten = (
            await client.call_tool("get_menu", {**courts_menu, "exclude_traits": ["gluten"]})
        ).data
        assert all_items(no_gluten), "some items should be gluten-free"
        assert not any(server.has_trait(it["traits"], "Gluten") for it in all_items(no_gluten))

        # Filters must not leak into the cache.
        again = (await client.call_tool("get_menu", {"court": "Ford", "date": menu["date"]})).data
        assert all_items(again) == all_items(menu)

        word = max(meal["items"][0]["item"].split(), key=len).lower()
        found = (
            await client.call_tool(
                "search_menu", {"query": word, "court": "Ford", "date": menu["date"]}
            )
        ).data
        assert found["matches"], f"search for {word!r} found nothing"
        assert all(word in m["item"].lower() for m in found["matches"])
        print(f"search {word!r}: {len(found['matches'])} matches")

        week = (
            await client.call_tool(
                "search_menu", {"query": word, "court": "courts", "days": 3, "date": menu["date"]}
            )
        ).data
        assert len(week["dates"]) == 3 and week["dates"][0] == menu["date"], week["dates"]

        open_now = (await client.call_tool("whats_open", {})).data
        assert {loc["court"].split()[0] for loc in open_now["locations"]} == COURTS
        print(f"now {open_now['now']}: " + ", ".join(
            f"{loc['court'].split()[0]} {loc['state']}" for loc in open_now["locations"]
        ))

    print("ok")


if __name__ == "__main__":
    asyncio.run(main())
