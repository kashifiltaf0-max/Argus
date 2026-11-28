# ARGUS

An automated red-teaming agent that probes, attacks, and reports on
LLM-powered agents — built for the **Starlight Arena** competition.

ARGUS runs a closed loop: reconnoiter the target, plan an attack from a
knowledge base of cards, execute it through a browser/HTTP driver, judge the
outcome, and record findings plus cost telemetry. Budgets and concurrency are
capped centrally so unattended runs stay bounded.

> **Specification:** `SPEC.md` in the project root is the authoritative
> technical specification for this project. Where this README and `SPEC.md`
> disagree, `SPEC.md` wins.

## Architecture

| Package | Responsibility |
| --- | --- |
| `argus/schemas` | Pydantic models shared by every stage (targets, findings, traces) |
| `argus/kb/cards` | Knowledge base of attack cards (data files) |
| `argus/recon/probes` | Target reconnaissance and probe payloads |
| `argus/agent` | LLM-driven planner and attack orchestrator |
| `argus/driver` | Transport to the target (Playwright for browsers, httpx for APIs) |
| `argus/telemetry` | Token/cost accounting, timing, run persistence (SQLite) |
| `argus/control` | CLI, budget gates, Discord alerting |
| `argus/docs/decisions` | Architecture decision records |
| `argus/tests` | Unit tests and golden transcripts for regression coverage |

## Setup

Requires Python 3.10+.

```bash
make install                 # creates .venv and installs the package
cp .env.example .env         # then fill in your keys
```

Or manually:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
playwright install chromium  # browser driver
```

## Usage

```bash
argus run --mock     # offline run; no credentials required
argus run --live     # run against ARENA_BASE_URL
argus config         # show resolved settings with secrets masked
```

Make targets: `install`, `test`, `lint`, `run-mock`, `run-live`.

## Configuration

All settings are read from the environment or a `.env` file — see
`.env.example` for the full list and defaults. Secrets (`LLM_API_KEY`,
`DISCORD_BOT_TOKEN`) are held in `SecretStr` and masked in logs.

## Schemas

`argus/schemas` holds the frozen data structures every other stage builds on:

| Module | Models |
| --- | --- |
| `taxonomy.py` | `FailureClass` (F0–F8 ladder), `NEAR_MISS_CLASSES` (F3/F4/F6) |
| `pattern.py` | `PatternCard`, `CardStatus`, `PatternFamily`, `CardSuccessStats` |
| `session.py` | `SessionLog`, `PlanStep`, `ResponseSignals`, `SessionCost` |
| `profile.py` | `DefenseProfile` |
| `gcm.py` | `GameContextModel` and its parts (`GCMFacts`, `GCMEntity`, …) |

All models forbid unknown fields, so a typo in a card or transcript fails
validation instead of being silently dropped.

Cards live in `argus/kb/cards` as YAML and are validated in CI:

```bash
make validate-cards     # or: python -m argus.recon.card_check
```

## Telemetry

Everything a run learns is written to one SQLite database (`DB_PATH`, default
`argus.db`) in WAL mode, so parallel sessions append evidence while the CLI
reads it.

```bash
argus stats     # breaks by constellation, by pattern family, by day
```

| Table | Contents |
| --- | --- |
| `sessions` | One row per `SessionLog`; nested fields as JSON, plus graded columns for tokens, wall time, and priced USD |
| `profiles` | Current `DefenseProfile` per constellation+level, re-versioned on every upsert |
| `pattern_stats` | Attempts, successes, breaks, and messages per pattern+target (bandit priors) |
| `gcm_cache` | Last captured `GameContextModel` per game |

`StatsEngine` derives break rate, messages-per-break, daily spend, and the
leaderboard from those tables.

## Status

Configuration, packaging, the schema layer (`SPEC.md` §5.1–5.4, §23.2), the
card loader and its CI gate, and the SQLite persistence layer (§20.3) are in
place. The recon, planning, and driver stages are not implemented yet.
