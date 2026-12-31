---
name: threeseats-parent-admin
description: Manage ThreeSeats family poker dojo quotas, bonus time, levels, and coach unlocks via the local `threeseats-admin` CLI.
---

# ThreeSeats Parent Admin (Hermes Skill Template)

Use this skill when a parent asks to check play duration, grant temporary bonus time/hands, adjust daily anti-addiction limits, promote/demote a player's level (L1–L4), or unlock a coach/sparring bot.

## Prerequisites

Set `THREESEATS_REPO` to your local clone path of the ThreeSeats repository (e.g. `export THREESEATS_REPO=/path/to/three-seats`).

## Safety Rules

1. **Always run `status` first** to confirm exact member IDs (`kid1`, `kid2`, etc.) and current usage before changing any quota or level.
2. **Never read, print, or transmit the parent PIN** or `.env` secrets.
3. All commands run strictly against the local SQLite database and loopback reload endpoint (`127.0.0.1`).

## Triggers & Exact Commands

### 1. Check today's play time, hands, and pending requests
```bash
uv run --directory "$THREESEATS_REPO" threeseats-admin status
```

### 2. Grant temporary daily bonus (e.g. +15 minutes / +15 hands)
```bash
uv run --directory "$THREESEATS_REPO" threeseats-admin grant --user kid1 --minutes 15 --hands 15
```

### 3. Adjust daily anti-addiction limits or curfew window
```bash
uv run --directory "$THREESEATS_REPO" threeseats-admin set-limit \
  --user kid1 \
  --weekday-minutes 30 \
  --weekend-minutes 45 \
  --daily-hands 40 \
  --curfew-start 21 \
  --curfew-end 8
```

### 4. Change learning level (L1–L4)
```bash
uv run --directory "$THREESEATS_REPO" threeseats-admin set-level --user kid1 --level 2
```

### 5. Unlock an advanced coach or sparring bot
```bash
uv run --directory "$THREESEATS_REPO" threeseats-admin unlock --user kid1 --character coach_preflop_detective
```

## Response Style

Summarize the resulting JSON cleanly for the parent (member name, updated remaining minutes/hands, or unlocked role). If `status` shows a different member name than requested, confirm with the parent before applying changes.
