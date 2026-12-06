#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["fastmcp>=2.10", "httpx", "tzdata"]
# ///
"""Remote MCP server for Purdue's dining courts API.

Lets Claude.ai and Claude mobile (which can't reach the API from their code
sandbox) answer dining questions through a custom connector.

Run locally (Streamable HTTP at http://localhost:8000/mcp):
    uv run mcp_server/server.py

FastMCP Gateway entry point: mcp_server/server.py:mcp
"""

from __future__ import annotations

import asyncio
import os
import time
import weakref
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

DINING_API_URL = "https://api.hfs.purdue.edu/menus/v3/GraphQL"
# Purdue's time zone. The host may run on UTC, so "today" must not come from
# the machine's clock.
PURDUE_TZ = ZoneInfo("America/Indiana/Indianapolis")
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MENU_CACHE_SECONDS = 30 * 60
LOCATIONS_CACHE_SECONDS = 6 * 60 * 60
MAX_SEARCH_DAYS = 7
MAX_CONCURRENT_REQUESTS = 8

LOCATIONS_QUERY = """
query getStartLocations {
  diningCourtCategories {
    name
    diningCourts {
      name
      formalName
    }
  }
}
"""

MENU_QUERY = """
query getLocationMenu($name: String!, $date: Date!) {
  diningCourtByName(name: $name) {
    formalName
    dailyMenu(date: $date) {
      meals {
        name
        status
        startTime
        endTime
        stations {
          name
          items {
            item {
              name
              traits {
                name
              }
            }
          }
        }
      }
    }
  }
}
"""

INSTRUCTIONS = """\
Purdue University (West Lafayette) dining court menus, from Purdue's public dining API.

- Dining courts: Earhart, Ford, Hillenbrand, Wiley, Windsor. court="courts" covers those 5;
  court="all" adds the other locations (1bowl, Pete's Za, Sushi Boss, On-the-GO! spots).
- Dates are Purdue local time (Eastern). Say which date you are answering for.
- Use search_menu when the user names a food, get_menu when they name a court, and
  whats_open for "what's open now". To find when a food is served this week, use
  search_menu with days=7 instead of calling it once per day.
- Search is a case-insensitive substring match on item names: keep queries short
  ("chicken", not "spicy chicken sandwich") and try related terms if nothing matches.
- Allergen traits (Gluten, Milk, Eggs, Soy, Wheat, Peanuts, Tree Nuts, Fish, Shellfish,
  Sesame, Coconut) mark what an item CONTAINS. Gluten-free means no "Gluten" trait:
  pass exclude_traits=["Gluten"]. Diet traits are "Vegetarian" and "Vegan".
- Results carry a warnings list (closed courts, meal names that matched nothing).
  Relay them naturally ("Windsor is closed today"), and check them before saying a food
  isn't served.
- Not affiliated with Purdue. Menus can change; for allergies, tell the user to confirm
  with dining staff.
"""

mcp = FastMCP("Purdue Dining", instructions=INSTRUCTIONS)

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)

_menu_cache: dict[tuple[str, str], tuple[float, dict]] = {}
_locations_cache: tuple[float, list] | None = None
# One semaphore per event loop: a module-level one would bind to the first loop.
_semaphores: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def request_slot():
    loop = asyncio.get_running_loop()
    if loop not in _semaphores:
        _semaphores[loop] = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
    return _semaphores[loop]


# --- API client -------------------------------------------------------------


async def graphql(client, operation_name, query, variables):
    payload = {"operationName": operation_name, "query": query, "variables": variables}
    async with request_slot():
        try:
            response = await client.post(DINING_API_URL, json=payload)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"dining API request failed: {exc}") from exc
    try:
        body = response.json()
    except ValueError as exc:
        raise RuntimeError(f"dining API returned non-JSON (HTTP {response.status_code})") from exc
    if body.get("errors") and not body.get("data"):
        messages = "; ".join(str(e.get("message", "?")) for e in body["errors"])
        raise RuntimeError(messages or f"dining API error (HTTP {response.status_code})")
    return body


def new_client():
    return httpx.AsyncClient(timeout=15)


async def get_locations(client):
    """[{category, locations: [{name, formal_name}]}], cached."""
    global _locations_cache
    if _locations_cache and time.monotonic() - _locations_cache[0] < LOCATIONS_CACHE_SECONDS:
        return _locations_cache[1]
    try:
        body = await graphql(client, "getStartLocations", LOCATIONS_QUERY, {})
    except RuntimeError as exc:
        raise ToolError(str(exc)) from exc
    categories = []
    for category in (body.get("data") or {}).get("diningCourtCategories") or []:
        locations = [
            {"name": court["name"], "formal_name": court.get("formalName") or court["name"]}
            for court in category.get("diningCourts") or []
            if court.get("name")
        ]
        categories.append({"category": category.get("name", ""), "locations": locations})
    if not categories:
        raise ToolError("the dining API returned no locations")
    _locations_cache = (time.monotonic(), categories)
    return categories


def parse_time(value):
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def clock(moment):
    """7:00 AM, in the time zone the API gave (Purdue's)."""
    hour = moment.hour % 12 or 12
    return f"{hour}:{moment.minute:02d} {'AM' if moment.hour < 12 else 'PM'}"


async def fetch_menu(client, court_name, date_str):
    """One location's menu for one date, flattened and cached:
    {court, formal_name, meals: [{name, status, hours, start, end, items}]},
    or {court, error} when the request failed (errors are not cached)."""
    key = (date_str, court_name)
    hit = _menu_cache.get(key)
    if hit and time.monotonic() - hit[0] < MENU_CACHE_SECONDS:
        return hit[1]
    try:
        body = await graphql(
            client, "getLocationMenu", MENU_QUERY, {"name": court_name, "date": date_str}
        )
    except RuntimeError as exc:
        return {"court": court_name, "error": str(exc)}
    court = (body.get("data") or {}).get("diningCourtByName")
    if not court:
        return {"court": court_name, "error": "unknown location"}
    meals = []
    for meal in (court.get("dailyMenu") or {}).get("meals") or []:
        items = []
        for station in meal.get("stations") or []:
            for entry in station.get("items") or []:
                item = entry.get("item")
                if not item:
                    continue
                traits = [t["name"] for t in (item.get("traits") or []) if t.get("name")]
                items.append({"station": station["name"], "item": item["name"], "traits": traits})
        start, end = parse_time(meal.get("startTime")), parse_time(meal.get("endTime"))
        meals.append(
            {
                "name": meal["name"],
                "status": meal.get("status") or "",
                "hours": f"{clock(start)}\N{EN DASH}{clock(end)}" if start and end else None,
                "start": start.isoformat() if start else None,
                "end": end.isoformat() if end else None,
                "items": items,
            }
        )
    entry = {
        "court": court_name,
        "formal_name": court.get("formalName") or court_name,
        "meals": meals,
    }
    _menu_cache[key] = (time.monotonic(), entry)
    return entry


async def fetch_menus(client, courts, date_str):
    """Menus for several courts in parallel. Returns (menus, warnings); each
    menu is a fresh copy, so filters may change it without touching the cache."""
    entries = await asyncio.gather(*(fetch_menu(client, c, date_str) for c in courts))
    menus, warnings = [], []
    for entry in entries:
        if "error" in entry:
            warnings.append(f"{entry['court']}: {entry['error']}")
            continue
        if not entry["meals"]:
            warnings.append(f"{entry['formal_name']}: closed or no menu for {date_str}")
        menus.append(
            {
                **entry,
                "meals": [{**m, "items": list(m["items"])} for m in entry["meals"]],
            }
        )
    return menus, warnings


# --- Argument resolution ------------------------------------------------------


def purdue_now():
    return datetime.now(PURDUE_TZ)


def resolve_date(date_arg, today=None):
    """today, tomorrow, yesterday, a weekday name (its next occurrence, counting
    today) or YYYY-MM-DD, relative to Purdue's current date."""
    today = today or purdue_now().date()
    arg = (date_arg or "today").strip().lower()
    if arg == "today":
        return today
    if arg == "tomorrow":
        return today + timedelta(days=1)
    if arg == "yesterday":
        return today - timedelta(days=1)
    if arg in WEEKDAYS:
        return today + timedelta(days=(WEEKDAYS.index(arg) - today.weekday()) % 7)
    try:
        return date.fromisoformat(arg)
    except ValueError:
        raise ToolError(
            f"invalid date {date_arg!r}: use today, tomorrow, yesterday, "
            "a weekday name (e.g. friday), or YYYY-MM-DD"
        ) from None


async def resolve_courts(client, court_arg):
    """'courts' = the 5 dining courts, 'all' = every location, otherwise one
    location name matched case-insensitively."""
    categories = await get_locations(client)
    arg = (court_arg or "").strip().lower()
    all_names = [loc["name"] for cat in categories for loc in cat["locations"]]
    if arg == "all":
        return all_names
    if arg == "courts":
        return [
            loc["name"]
            for cat in categories
            if cat["category"] == "Dining Courts"
            for loc in cat["locations"]
        ]
    for cat in categories:
        for loc in cat["locations"]:
            if arg in (loc["name"].lower(), loc["formal_name"].lower()):
                return [loc["name"]]
    raise ToolError(
        f"unknown location {court_arg!r}. Use 'courts', 'all', or one of: {', '.join(all_names)}"
    )


# --- Filters ------------------------------------------------------------------


def has_trait(traits, name):
    return any(t.lower() == name.lower() for t in traits)


def filter_meals(menus, meal):
    """Keep only meals named `meal` (case-insensitive). Warn if it matched nothing."""
    if not meal:
        return []
    target = meal.strip().lower()
    seen = {m["name"] for entry in menus for m in entry["meals"]}
    for entry in menus:
        entry["meals"] = [m for m in entry["meals"] if m["name"].strip().lower() == target]
    if seen and not any(entry["meals"] for entry in menus):
        return [f"no meal named {meal!r}; meals served were: {', '.join(sorted(seen))}"]
    return []


def filter_items(menus, diet, exclude_traits):
    """Keep items matching the diet (vegetarian also accepts vegan items) and
    containing none of exclude_traits."""
    excluded = [t for t in (exclude_traits or []) if t.strip()]
    if not diet and not excluded:
        return

    def keep(item):
        traits = item["traits"]
        if diet == "vegan" and not has_trait(traits, "Vegan"):
            return False
        if diet == "vegetarian" and not (
            has_trait(traits, "Vegetarian") or has_trait(traits, "Vegan")
        ):
            return False
        return not any(has_trait(traits, t.strip()) for t in excluded)

    for entry in menus:
        for meal in entry["meals"]:
            meal["items"] = [it for it in meal["items"] if keep(it)]


async def load(client, court, date_str, meal, diet, exclude_traits):
    courts = await resolve_courts(client, court)
    menus, warnings = await fetch_menus(client, courts, date_str)
    warnings += filter_meals(menus, meal)
    filter_items(menus, diet, exclude_traits)
    return menus, warnings


# --- Tools --------------------------------------------------------------------

Diet = Literal["vegetarian", "vegan"]


@mcp.tool(annotations=READ_ONLY)
async def list_locations() -> dict:
    """List every Purdue dining location, grouped by category. Use the `name`
    values as `court` in the other tools."""
    async with new_client() as client:
        return {"categories": await get_locations(client)}


@mcp.tool(annotations=READ_ONLY)
async def get_menu(
    court: str,
    date: str = "today",
    meal: str | None = None,
    diet: Diet | None = None,
    exclude_traits: list[str] | None = None,
) -> dict:
    """Menu for a dining location on one date, grouped by meal, with each meal's
    hours and every item's station and traits.

    Args:
        court: a location name (e.g. "Ford", case-insensitive), "courts" for the 5
            dining courts, or "all" for every location.
        date: "today" (default), "tomorrow", "yesterday", a weekday ("friday" = its
            next occurrence, counting today) or YYYY-MM-DD. Purdue local time.
        meal: one meal, e.g. "breakfast", "lunch", "dinner", "brunch", "late lunch".
            Pass it whenever the user means one meal: full days are large.
        diet: "vegetarian" (includes vegan items) or "vegan" to keep only those items.
        exclude_traits: drop items containing any of these, e.g. ["Gluten"] for
            gluten-free, ["Milk", "Eggs"].
    """
    day = resolve_date(date).isoformat()
    async with new_client() as client:
        menus, warnings = await load(client, court, day, meal, diet, exclude_traits)
    return {"date": day, "menus": menus, "warnings": warnings}


@mcp.tool(annotations=READ_ONLY)
async def search_menu(
    query: str,
    court: str = "all",
    date: str = "today",
    days: int = 1,
    meal: str | None = None,
    diet: Diet | None = None,
    exclude_traits: list[str] | None = None,
) -> dict:
    """Find menu items whose name contains `query` (case-insensitive substring).
    Returns each match's date, location, meal, hours, station and traits.

    Args:
        query: short text, e.g. "chicken", "pizza", "pad thai".
        court: a location name, "courts" for the 5 dining courts, or "all" (default).
        date: first date to search: "today" (default), "tomorrow", a weekday, or YYYY-MM-DD.
        days: how many consecutive days to search, starting at `date` (1-7). Use 7 for
            "when is X served this week?".
        meal: only search this meal, e.g. "dinner".
        diet: "vegetarian" (includes vegan items) or "vegan".
        exclude_traits: drop items containing any of these, e.g. ["Gluten"].
    """
    needle = query.strip().lower()
    if not needle:
        raise ToolError("query must not be empty")
    if not 1 <= days <= MAX_SEARCH_DAYS:
        raise ToolError(f"days must be between 1 and {MAX_SEARCH_DAYS}")
    start = resolve_date(date)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    async with new_client() as client:
        results = await asyncio.gather(
            *(load(client, court, d, meal, diet, exclude_traits) for d in dates)
        )
    matches, warnings = [], []
    for day, (menus, day_warnings) in zip(dates, results):
        warnings += [f"{day}: {w}" for w in day_warnings] if days > 1 else day_warnings
        for entry in menus:
            for m in entry["meals"]:
                for it in m["items"]:
                    if needle in it["item"].lower():
                        matches.append(
                            {
                                "date": day,
                                "court": entry["formal_name"],
                                "meal": m["name"],
                                "hours": m["hours"],
                                "station": it["station"],
                                "item": it["item"],
                                "traits": it["traits"],
                            }
                        )
    return {"query": query, "dates": dates, "matches": matches, "warnings": warnings}


@mcp.tool(annotations=READ_ONLY)
async def whats_open(court: str = "courts") -> dict:
    """What is being served right now (Purdue time) at each location: the meal
    that's open and when it closes, otherwise the next meal today and when it
    opens. Also lists today's meal hours. Use get_menu for the food itself.

    Args:
        court: a location name, "courts" (default, the 5 dining courts) or "all".
    """
    now = purdue_now()
    day = now.date().isoformat()
    async with new_client() as client:
        courts = await resolve_courts(client, court)
        menus, warnings = await fetch_menus(client, courts, day)
    locations = []
    for entry in menus:
        windows = [
            (datetime.fromisoformat(m["start"]), datetime.fromisoformat(m["end"]), m["name"])
            for m in entry["meals"]
            if m["start"] and m["end"]
        ]
        windows.sort()
        status = {"state": "closed today", "meal": None}
        if windows:
            status = {"state": "done for the day", "meal": None}
            for start, end, name in windows:
                if start <= now < end:
                    minutes = int((end - now).total_seconds() // 60)
                    status = {"state": "open", "meal": name, "closes": clock(end),
                              "closes_in_minutes": minutes}
                    break
                if now < start:
                    minutes = int((start - now).total_seconds() // 60)
                    status = {"state": "opens later", "meal": name, "opens": clock(start),
                              "opens_in_minutes": minutes}
                    break
        locations.append(
            {
                "court": entry["formal_name"],
                **status,
                "todays_hours": [
                    {"meal": m["name"], "hours": m["hours"] or m["status"]} for m in entry["meals"]
                ],
            }
        )
    return {
        "now": now.strftime("%A %Y-%m-%d ") + clock(now),
        "locations": locations,
        "warnings": warnings,
    }


if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
