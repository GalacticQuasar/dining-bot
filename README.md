# Dining Bot

Purdue Dining Courts Bot: a CLI for Purdue's dining menus API plus an [Agent Skills](https://agentskills.io) skill that lets any AI agent answer dining questions.

[![purdue-dining](https://skills.sh/b/GalacticQuasar/dining-bot?label=purdue-dining)](https://skills.sh/GalacticQuasar/dining-bot)

## Install the agent skill

Works with any Agent Skills-compatible agent (opencode, Claude Code, VS Code/Copilot, Gemini CLI, Codex, Goose, ...):

```bash
npx skills add GalacticQuasar/dining-bot
```

The CLI prompts you for which agent and whether to install project-level or global (`-g`). Add `-s purdue-dining` to skip the skill picker.

Or install manually:

```bash
git clone https://github.com/GalacticQuasar/dining-bot ~/.agents/skills/purdue-dining
```

Note: cloning the full repo puts the skill folder one level deep. For a clean manual install, copy just the skill directory:

```bash
git clone https://github.com/GalacticQuasar/dining-bot /tmp/dining-bot \
  && mkdir -p ~/.agents/skills \
  && cp -r /tmp/dining-bot/.agents/skills/purdue-dining ~/.agents/skills/
```

Then just ask your agent things like:

- "What are some chicken options for dinner today?"
- "What's for lunch at Ford tomorrow?"
- "Where can I get a vegan dinner tonight?"
- "When is pad thai available this week?"

## Use it in Claude.ai and Claude mobile (connector)

The skill needs network access, which Claude.ai's code sandbox (and so the Claude mobile app) doesn't allow. For those, use the remote MCP server in `mcp_server/` as a custom connector instead:

1. In Claude.ai, open **Settings → Connectors → Add custom connector** (on Team/Enterprise plans an admin adds it).
2. Paste the server URL: `https://<your-deployment>.fastmcp.app/mcp`. No sign-in is needed, since the menus are public.
3. Turn the connector on in a chat. Connectors you add on the web also show up in the mobile app.

It offers four read-only tools: `list_locations`, `get_menu` (court, date, meal, vegetarian/vegan, excluded allergens), `search_menu` (including searching up to 7 days at once, for "when is pad thai this week?") and `whats_open` (what's being served right now, in Purdue time).

Run it locally (Streamable HTTP at `http://localhost:8000/mcp`, port set by `PORT`):

```bash
uv run mcp_server/server.py
npx @modelcontextprotocol/inspector   # then connect to http://localhost:8000/mcp
uv run mcp_server/test_server.py      # smoke test against the live API
```

To host your own copy on [FastMCP Gateway](https://horizon.prefect.io) (formerly FastMCP Cloud / Prefect Horizon; free for personal projects): sign in with GitHub, create a project from your fork, set the entry point to `mcp_server/server.py:mcp`, and turn authentication off so anyone can use the URL. Dependencies are listed in `mcp_server/requirements.txt`.

## The skill

Located at `.agents/skills/purdue-dining/` (the cross-client convention every spec-compliant agent discovers):

```
.agents/skills/purdue-dining/
├── SKILL.md          # When to activate + how to answer dining questions
└── scripts/
    └── menu.py       # Self-contained CLI (PEP 723; runs via uv with no install)
```

It queries [Purdue's dining API](https://api.hfs.purdue.edu/menus/v3/GraphQL) (unofficial) to list locations, show menus by court/date/meal, search items, and filter by dietary traits (Vegan, Vegetarian, Gluten, allergens, ...).

## CLI usage

The script works standalone, no agent needed:

```bash
# Preferred: self-contained (auto-installs requests via uv)
uv run .agents/skills/purdue-dining/scripts/menu.py --help

# Plain python3 (requires requests)
python3 .agents/skills/purdue-dining/scripts/menu.py --help
```

Examples:

```bash
python3 .agents/skills/purdue-dining/scripts/menu.py locations
python3 .agents/skills/purdue-dining/scripts/menu.py menu --court Ford --date today --meal dinner
python3 .agents/skills/purdue-dining/scripts/menu.py search "chicken" --court courts --meal dinner
python3 .agents/skills/purdue-dining/scripts/menu.py menu --court all --date friday --json
```

`--date` accepts `today` (default), `tomorrow`, `yesterday`, a weekday (`friday` = next occurrence), or `YYYY-MM-DD`. `--court` accepts a court name (`Ford`), `courts` (the 5 dining courts), or `all` (every location).

There's also `script.py`, the original interactive CLI (pick a court and date from prompts).

## TUI

`tui.py` is a terminal UI ([Textual](https://textual.textualize.io/)) showing all five dining courts plus 1bowl at Meredith Hall side by side, fetched in parallel:

```bash
uv run tui.py
```

Each pane scrolls independently. Panes share the window's width, locations with nothing to show (closed, or not serving the chosen meal) shrink to a narrow strip, and on narrow terminals the row of panes scrolls horizontally. Each meal shows its hours and, for today, how long until it opens or closes. Days you've viewed, plus the next day, are kept in memory, so switching between them is instant. The default theme is black and gold; `ctrl+p` can switch it for the session.

| Key | Action |
|-----|--------|
| `←` `→` | Move between locations |
| `↑` `↓` / `PgUp` `PgDn` | Scroll the focused pane |
| `n` / `p` | Next / previous day |
| `t` | Today |
| `m` / `M` | Next / previous meal served that day, then all meals (starts on the meal being served now) |
| `b` / `l` / `d` / `a` | Breakfast / lunch / dinner / all meals |
| `f` | Vegetarian only, vegan only, off |
| `/` | Search items (`Enter` keeps the search, `Esc` clears it) |
| `c` | Choose which locations to show (until you quit) |
| `v` | Toggle diet/allergen labels (off by default; a legend explains the codes) |
| `?` | Show or hide every key |
| `q` | Quit |

Headless smoke test (no TTY needed): `uv run test_tui.py`

## Features

- Browse menus by dining court, date, and meal
- Search for foods across all dining locations
- Dietary filtering (vegan, vegetarian, gluten-free, allergens) via item traits
- JSON output (`--json`) for programmatic use

## Requirements

- Python 3.8+ for the CLI, 3.9+ for the TUI, 3.10+ for the MCP server
- [`uv`](https://docs.astral.sh/uv/) (recommended; installs dependencies automatically), or install them yourself: `requests` for the CLI, `textual` and `httpx` for the TUI, `fastmcp` and `httpx` for the MCP server
- Network access to `api.hfs.purdue.edu`

## Disclaimer

Not affiliated with or endorsed by Purdue University. Menu data comes from Purdue's public dining API and may be incomplete or out of date. Always confirm with [Purdue Dining](https://dining.purdue.edu/) if accuracy matters (allergens especially).

## License

[MIT](LICENSE)
