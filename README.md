# ThreeSeats

A family-friendly, non-monetary No-Limit Texas Hold'em dojo designed for parents and kids to learn probability, decision-making, and composure together—powered by a deterministic poker engine (`pokerkit`), hireable AI coaches & sparring bots, PHH-compatible timeline replay, expectation-gap calibration, and server-authoritative parental guardrails.

- **License**: MIT ([LICENSE](./LICENSE))
- **Product Spec**: [PRD.md](./PRD.md)
- **Architecture**: [ARCHITECTURE.md](./ARCHITECTURE.md)

## Key Features

- **Deterministic Poker Engine (`pokerkit`)**: TDA-aligned betting, side pots, odd chips, exact/fixed-seed Monte Carlo equity, and zero-drift PHH replay & parallel branch simulation.
- **Expectation-Gap Calibration Loop**: Step-by-step teaching cards mask win probability until the player estimates first (4 buckets or slider), then reveal the signed gap, human mental-model rules (5-tier preflop anchors, classic preflop matchups, Rule of 2 and 4), and per-step replay badges.
- **Hireable AI Coaches & Sparring Bots**: Dual-track coach architecture (`local_fallback` out of the box, plus optional `openai_compat`, `pi_rpc`, and `geminidock` providers) with kid-safe Output Guard (no direct-play orders mid-hand, L1/L2 jargon filtering) and 1-on-1 live table-side consultation.
- **Solo & Family Modes**: 1–3 human players with personality sparring bots, 3-minute mini-theater drills (hand rank, pot odds, preflop equity intuition), 13×13 preflop sticker atlas, 10-hand sprint drill, turbo blind tournament, and theater replay voting.
- **Parental Guardrails**: Family account binding with parent PIN lock, daily time/hand quotas, eye-rest reminders, curfew window, backstage 3-line parent briefs, and local `threeseats-admin` CLI.

## Quick Start

### Prerequisites

- Python `>= 3.11` with [`uv`](https://docs.astral.sh/uv/)
- Node.js `>= 20` with [`pnpm`](https://pnpm.io/)

### 1. Install Dependencies & Build Frontend

```bash
uv sync --extra dev
cd frontend && pnpm install && pnpm build && cd ..
```

### 2. Configure Environment (Optional)

By default, ThreeSeats runs completely offline with `local_fallback` coaching and no external API keys required. To customize ports, member names, AI coach providers, or notifications:

```bash
cp .env.example .env
```

See [`.env.example`](./.env.example) for all supported options (`THREESEATS_PORT`, `THREESEATS_DATA_DIR`, `THREESEATS_COACH_HOT_PROVIDER`, `THREESEATS_COACH_DEEP_PROVIDER`, `THREESEATS_NOTIFY_PROVIDER`, etc.).

### 3. Start Server

```bash
uv run threeseats-server
```

Open `http://127.0.0.1:3890` in your browser (or `http://<your-lan-ip>:3890` from tablets on your home Wi-Fi).

### 4. Run Tests

```bash
uv run pytest -v
```
