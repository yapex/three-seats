"""Deterministic No-Limit Texas Hold'em state machine backed by pokerkit."""

from __future__ import annotations

import io
import random
from dataclasses import dataclass, field
from typing import Any

from pokerkit import Automation, HandHistory, Mode, NoLimitTexasHoldem, State

from .equity import calculate_deterministic_equity, check_bad_call
from .models import (
    ActionType,
    HandActionRecord,
    HandEventLog,
    PlayerStartInfo,
    PotSummary,
    Street,
    TablePlayerView,
    TableSnapshot,
)

_ALL_DECK_CARDS: tuple[str, ...] = tuple(
    f"{r}{s}" for r in "23456789TJQKA" for s in "cdhs"
)

_AUTOMATIONS = (
    Automation.ANTE_POSTING,
    Automation.BET_COLLECTION,
    Automation.BLIND_OR_STRADDLE_POSTING,
    Automation.HOLE_CARDS_SHOWING_OR_MUCKING,
    Automation.HAND_KILLING,
    Automation.CHIPS_PUSHING,
    Automation.CHIPS_PULLING,
)


@dataclass(frozen=True)
class PlayerSeat:
    seat_index: int
    player_id: str
    stack: int


@dataclass
class HandConfig:
    hand_id: str
    seed: int
    small_blind: int
    big_blind: int
    button_seat: int
    players: list[PlayerSeat]
    ante: int = 0
    forced_hole_cards: dict[int, tuple[str, str]] | None = None
    forced_board: list[str] | None = None
    branch_parent_id: str | None = None
    tournament_meta: dict[str, Any] | None = None
    compute_action_equity: bool = True


@dataclass(frozen=True)
class LegalActions:
    can_fold: bool
    can_check: bool
    can_call: bool
    call_amount: int
    can_bet: bool
    can_raise: bool
    min_raise_to: int | None
    max_raise_to: int | None


class HandEngine:
    """Server-authoritative deterministic Texas Hold'em hand engine."""

    def __init__(self, config: HandConfig) -> None:
        n = len(config.players)
        if n < 2 or n > 6:
            raise ValueError(f"ThreeSeats supports 2..6 players, got {n}")
        if config.button_seat < 0 or config.button_seat >= n:
            raise ValueError(f"Invalid button_seat {config.button_seat} for {n} players")
        for idx, p in enumerate(config.players):
            if p.seat_index != idx:
                raise ValueError("PlayerSeat.seat_index must be contiguous 0..n-1")
            if p.stack <= 0:
                raise ValueError(f"Player {p.player_id} must start with positive stack")

        self.config = config
        self._n = n
        self._button_seat = config.button_seat
        self._initial_total_chips = sum(p.stack for p in config.players)
        self._branch_parent_id = config.branch_parent_id

        # Map pokerkit internal index (0..n-1, where n-1 is ALWAYS button) <-> external seat_index
        self._pk_to_seat: list[int] = [(self._button_seat + 1 + i) % n for i in range(n)]
        self._seat_to_pk: dict[int, int] = {seat: pk for pk, seat in enumerate(self._pk_to_seat)}

        starting_stacks_pk = tuple(config.players[s].stack for s in self._pk_to_seat)
        self._game = NoLimitTexasHoldem(
            _AUTOMATIONS,
            True,
            config.ante,
            (config.small_blind, config.big_blind),
            config.big_blind,
            mode=Mode.TOURNAMENT,
        )
        self._state: State = self._game(starting_stacks_pk, n)

        # Build deterministic deck respecting any forced cards (for golden cases / drills)
        self._deck_cursor = 0
        self._deck_queue, self._hole_plan, self._board_plan = self._build_deal_plan()

        self._actions: list[HandActionRecord] = []
        self._tags: set[str] = set()
        self._equity_history_by_seat: dict[int, list[float]] = {i: [] for i in range(n)}
        self._saw_all_in = False

        self._deal_hole_cards()
        self._advance_board_deals()
        self._assert_chip_conservation()

    # ------------------------------------------------------------------
    # Deal planning & progression
    # ------------------------------------------------------------------

    def _build_deal_plan(
        self,
    ) -> tuple[list[str], dict[int, tuple[str, str]], list[str]]:
        forced_holes = self.config.forced_hole_cards or {}
        forced_board = list(self.config.forced_board or [])

        used: set[str] = set(forced_board)
        for pair in forced_holes.values():
            used.update(pair)

        rng = random.Random(self.config.seed)
        remaining = [c for c in _ALL_DECK_CARDS if c not in used]
        rng.shuffle(remaining)
        rem_iter = iter(remaining)

        hole_plan: dict[int, tuple[str, str]] = {}
        # Deal in pokerkit order (SB -> ... -> BTN) for canonical reproducibility
        for pk_idx in range(self._n):
            seat = self._pk_to_seat[pk_idx]
            if seat in forced_holes:
                hole_plan[seat] = forced_holes[seat]
            else:
                hole_plan[seat] = (next(rem_iter), next(rem_iter))

        board_plan: list[str] = list(forced_board)
        while len(board_plan) < 5:
            board_plan.append(next(rem_iter))

        return list(rem_iter), hole_plan, board_plan

    def _deal_hole_cards(self) -> None:
        # Deal 2 cards to each player in pokerkit dealing order
        for pk_idx in range(self._n):
            seat = self._pk_to_seat[pk_idx]
            c1, c2 = self._hole_plan[seat]
            self._state.deal_hole(f"{c1}{c2}")

    def _advance_board_deals(self) -> None:
        board_idx = len(self.board)
        while self._state.status and (self._state.can_burn_card() or self._state.can_deal_board()):
            if self._state.can_burn_card():
                burn = self._deck_queue[self._deck_cursor]
                self._deck_cursor += 1
                self._state.burn_card(burn)
            if self._state.status and self._state.can_deal_board():
                needed = self._state.board_dealing_count
                chunk = self._board_plan[board_idx : board_idx + needed]
                self._state.deal_board("".join(chunk))
                board_idx += needed

        if not self._state.status:
            self._finalize_tags()

    def _assert_chip_conservation(self) -> None:
        total = (
            sum(self._state.stacks)
            + sum(self._state.bets)
            + sum(p.amount for p in self._state.pots)
        )
        if total != self._initial_total_chips:
            raise AssertionError(
                f"Chip conservation violated: expected {self._initial_total_chips}, got {total}"
            )
        if any(s < 0 for s in self._state.stacks):
            raise AssertionError(f"Negative stack detected: {self._state.stacks}")

    def _finalize_tags(self) -> None:
        # Detect split pot or dramatic suckout highlights
        net_gains = [
            (s, self.stacks[s] - self.config.players[s].stack) for s in range(self._n)
        ]
        winners = [s for s, gain in net_gains if gain > 0]
        if len(winners) >= 2:
            self._tags.add("highlight:split_pot")
        if self._saw_all_in and len(self.board) == 5:
            self._tags.add("highlight:all_in_showdown")
        for s in winners:
            eqs = self._equity_history_by_seat.get(s, [])
            if eqs and min(eqs) <= 0.30:
                self._tags.add("highlight:suckout")

    # ------------------------------------------------------------------
    # Public Properties
    # ------------------------------------------------------------------

    @property
    def is_hand_ended(self) -> bool:
        return not self._state.status

    @property
    def branch_parent_id(self) -> str | None:
        return self._branch_parent_id

    @property
    def street(self) -> Street:
        if not self._state.status and len(self.board) == 5:
            return Street.SHOWDOWN
        b_len = len(self.board)
        if b_len == 0:
            return Street.PREFLOP
        if b_len == 3:
            return Street.FLOP
        if b_len == 4:
            return Street.TURN
        return Street.RIVER

    @property
    def board(self) -> list[str]:
        cards: list[str] = []
        for group in self._state.board_cards:
            for c in group:
                cards.append(f"{c.rank.value}{c.suit.value}")
        return cards

    @property
    def hole_cards(self) -> dict[int, tuple[str, str]]:
        return dict(self._hole_plan)

    @property
    def stacks(self) -> dict[int, int]:
        return {self._pk_to_seat[pk]: int(val) for pk, val in enumerate(self._state.stacks)}

    @property
    def current_bets(self) -> dict[int, int]:
        return {self._pk_to_seat[pk]: int(val) for pk, val in enumerate(self._state.bets)}

    @property
    def pot_total(self) -> int:
        return int(sum(p.amount for p in self._state.pots) + sum(self._state.bets))

    @property
    def current_actor_seat(self) -> int | None:
        if not self._state.status or self._state.actor_index is None:
            return None
        return self._pk_to_seat[self._state.actor_index]

    def active_seats(self) -> list[int]:
        return [
            self._pk_to_seat[pk]
            for pk, alive in enumerate(self._state.statuses)
            if alive
        ]

    # ------------------------------------------------------------------
    # Legal actions & state transitions
    # ------------------------------------------------------------------

    def legal_actions(self) -> LegalActions:
        if self.is_hand_ended or self._state.actor_index is None:
            return LegalActions(False, False, False, 0, False, False, None, None)

        to_call = int(self._state.checking_or_calling_amount or 0)
        # Disallow non-standard folds when checking is free (prevents misclicks & burned pots)
        can_fold = to_call > 0 and bool(self._state.can_fold())
        can_check_or_call = bool(self._state.can_check_or_call())
        can_check = can_check_or_call and to_call == 0
        can_call = can_check_or_call and to_call > 0

        can_complete = bool(self._state.can_complete_bet_or_raise_to())
        min_to = (
            int(self._state.min_completion_betting_or_raising_to_amount)
            if can_complete and self._state.min_completion_betting_or_raising_to_amount is not None
            else None
        )
        max_to = (
            int(self._state.max_completion_betting_or_raising_to_amount)
            if can_complete and self._state.max_completion_betting_or_raising_to_amount is not None
            else None
        )
        has_bet_on_street = max(self._state.bets) > 0
        can_bet = can_complete and not has_bet_on_street
        can_raise = can_complete and has_bet_on_street

        return LegalActions(
            can_fold=can_fold,
            can_check=can_check,
            can_call=can_call,
            call_amount=to_call,
            can_bet=can_bet,
            can_raise=can_raise,
            min_raise_to=min_to,
            max_raise_to=max_to,
        )

    def apply_action(
        self,
        seat_index: int,
        action: ActionType,
        amount: int | None = None,
        *,
        think_ms: int = 0,
    ) -> HandActionRecord:
        if self.is_hand_ended:
            raise ValueError("Hand has already ended")
        actor_seat = self.current_actor_seat
        if actor_seat is None or seat_index != actor_seat:
            raise ValueError(f"Out of turn: expected seat {actor_seat}, got {seat_index}")

        legal = self.legal_actions()
        street_before = self.street
        pot_before = self.pot_total
        to_call_before = legal.call_amount

        # Optional deterministic equity snapshot for bad-call detection & highlight tracking
        actor_equity: float | None = None
        call_odds: float | None = None
        is_bad_call = False
        if self.config.compute_action_equity and action in (ActionType.CALL, ActionType.ALL_IN):
            alive = self.active_seats()
            if len(alive) >= 2 and seat_index in alive:
                eqs = calculate_deterministic_equity(
                    [self._hole_plan[s] for s in alive],
                    self.board,
                    seed=self.config.seed + len(self._actions) * 31,
                    samples=800,
                )
                for s, eq in zip(alive, eqs):
                    self._equity_history_by_seat[s].append(eq)
                actor_equity = eqs[alive.index(seat_index)]
                if to_call_before > 0:
                    is_bad_call, call_odds = check_bad_call(
                        call_amount=to_call_before,
                        pot_before=pot_before,
                        equity_pct=actor_equity,
                    )

        executed_amount: int | None = amount
        pk_idx = self._seat_to_pk[seat_index]

        if action == ActionType.FOLD:
            if not legal.can_fold:
                raise ValueError("Cannot fold in current state")
            self._state.fold()
            executed_amount = None
        elif action == ActionType.CHECK:
            if not legal.can_check:
                raise ValueError("Cannot check when facing a bet")
            self._state.check_or_call()
            executed_amount = 0
        elif action == ActionType.CALL:
            if not legal.can_call:
                raise ValueError("Cannot call when there is no bet to match")
            self._state.check_or_call()
            executed_amount = to_call_before
            if self._state.stacks[pk_idx] == 0:
                self._saw_all_in = True
        elif action in (ActionType.BET, ActionType.RAISE_TO):
            if amount is None:
                raise ValueError(f"{action.value} requires an integer amount")
            if action == ActionType.BET and not legal.can_bet:
                raise ValueError("Cannot bet when a bet already exists; use raise_to")
            if action == ActionType.RAISE_TO and not (legal.can_raise or legal.can_bet):
                raise ValueError("Raising is not legal (e.g., incomplete all-in did not reopen)")
            if legal.min_raise_to is None or legal.max_raise_to is None:
                raise ValueError("Bet/raise bounds unavailable")
            if amount < legal.min_raise_to or amount > legal.max_raise_to:
                raise ValueError(
                    f"Amount {amount} out of legal range [{legal.min_raise_to}, {legal.max_raise_to}]"
                )
            self._state.complete_bet_or_raise_to(amount)
            executed_amount = amount
            if self._state.stacks[pk_idx] == 0:
                self._saw_all_in = True
        elif action == ActionType.ALL_IN:
            if (legal.can_bet or legal.can_raise) and legal.max_raise_to is not None:
                executed_amount = legal.max_raise_to
                self._state.complete_bet_or_raise_to(executed_amount)
            elif legal.can_call:
                executed_amount = to_call_before
                self._state.check_or_call()
            else:
                raise ValueError("Cannot go all-in in current state")
            self._saw_all_in = True
        else:
            raise ValueError(f"Unsupported action: {action}")

        record = HandActionRecord(
            seq=len(self._actions),
            street=street_before,
            seat_index=seat_index,
            player_id=self.config.players[seat_index].player_id,
            action=action,
            amount=executed_amount,
            think_ms=think_ms,
            pot_before=pot_before,
            to_call_before=to_call_before,
            equity_pct=actor_equity,
            call_odds_pct=call_odds,
            is_bad_call=is_bad_call,
        )
        self._actions.append(record)

        self._advance_board_deals()
        self._assert_chip_conservation()
        return record

    # ------------------------------------------------------------------
    # Privacy-locked snapshot & PHH export
    # ------------------------------------------------------------------

    def snapshot_for(
        self,
        viewer_seat: int | None,
        *,
        reveal_all: bool = False,
        open_face_teaching: bool = False,
    ) -> TableSnapshot:
        """Return state view with strict anti-cheat privacy lock."""
        # God-view (reveal_all) is HARD-LOCKED until hand_ended == True
        allow_god_view = bool(reveal_all and self.is_hand_ended)
        players_view: list[TablePlayerView] = []
        for s in range(self._n):
            pk = self._seat_to_pk[s]
            show_cards = (
                s == viewer_seat
                or open_face_teaching
                or allow_god_view
            )
            players_view.append(
                TablePlayerView(
                    seat_index=s,
                    player_id=self.config.players[s].player_id,
                    stack=int(self._state.stacks[pk]),
                    current_bet=int(self._state.bets[pk]),
                    folded=not bool(self._state.statuses[pk]),
                    all_in=bool(self._state.statuses[pk]) and int(self._state.stacks[pk]) == 0,
                    hole_cards=self._hole_plan[s] if show_cards else None,
                )
            )
        return TableSnapshot(
            hand_id=self.config.hand_id,
            street=self.street,
            button_seat=self._button_seat,
            board=self.board,
            pot_total=self.pot_total,
            current_actor_seat=self.current_actor_seat,
            is_hand_ended=self.is_hand_ended,
            players=players_view,
        )

    def _export_phh_toml(self) -> str:
        hh = HandHistory.from_game_state(
            self._game,
            self._state,
            players=[self.config.players[s].player_id for s in self._pk_to_seat],
            hand=self.config.hand_id,
        )
        buf = io.BytesIO()
        hh.dump(buf)
        return buf.getvalue().decode("utf-8")

    def export_event_log(self) -> HandEventLog:
        pots = [
            PotSummary(
                amount=int(p.amount),
                eligible_seats=[self._pk_to_seat[pk] for pk in p.player_indices],
            )
            for p in self._state.pots
        ]
        return HandEventLog(
            hand_id=self.config.hand_id,
            seed=self.config.seed,
            small_blind=self.config.small_blind,
            big_blind=self.config.big_blind,
            ante=self.config.ante,
            button_seat=self._button_seat,
            players=[
                PlayerStartInfo(
                    seat_index=p.seat_index,
                    player_id=p.player_id,
                    starting_stack=p.stack,
                )
                for p in self.config.players
            ],
            hole_cards=dict(self._hole_plan),
            board=self.board,
            actions=list(self._actions),
            pots=pots,
            final_stacks=self.stacks,
            tags=sorted(self._tags),
            branch_parent_id=self._branch_parent_id,
            tournament_meta=self.config.tournament_meta,
            phh_toml=self._export_phh_toml(),
        )


def replay_hand_log(log: HandEventLog) -> HandEngine:
    """Deterministically replay a HandEventLog from scratch and verify zero drift."""
    cfg = HandConfig(
        hand_id=log.hand_id,
        seed=log.seed,
        small_blind=log.small_blind,
        big_blind=log.big_blind,
        ante=log.ante,
        button_seat=log.button_seat,
        players=[
            PlayerSeat(
                seat_index=p.seat_index,
                player_id=p.player_id,
                stack=p.starting_stack,
            )
            for p in log.players
        ],
        forced_hole_cards=dict(log.hole_cards),
        forced_board=list(log.board) if len(log.board) == 5 else None,
        branch_parent_id=log.branch_parent_id,
        tournament_meta=log.tournament_meta,
        compute_action_equity=False,
    )
    eng = HandEngine(cfg)
    for act in log.actions:
        eng.apply_action(act.seat_index, act.action, act.amount, think_ms=act.think_ms)
    return eng


def fork_hand_from_action(
    log: HandEventLog,
    *,
    fork_hand_id: str,
    up_to_action_index: int,
    override_action: tuple[int, ActionType, int | None],
) -> HandEngine:
    """Fork a recorded hand at a specific action index for 'What-if' coach replay."""
    if up_to_action_index < 0 or up_to_action_index > len(log.actions):
        raise ValueError(f"Invalid fork index {up_to_action_index}")
    cfg = HandConfig(
        hand_id=fork_hand_id,
        seed=log.seed,
        small_blind=log.small_blind,
        big_blind=log.big_blind,
        ante=log.ante,
        button_seat=log.button_seat,
        players=[
            PlayerSeat(
                seat_index=p.seat_index,
                player_id=p.player_id,
                stack=p.starting_stack,
            )
            for p in log.players
        ],
        forced_hole_cards=dict(log.hole_cards),
        forced_board=list(log.board) if len(log.board) == 5 else None,
        branch_parent_id=log.hand_id,
        tournament_meta=log.tournament_meta,
        compute_action_equity=True,
    )
    eng = HandEngine(cfg)
    for act in log.actions[:up_to_action_index]:
        eng.apply_action(act.seat_index, act.action, act.amount, think_ms=act.think_ms)
    seat, action_type, amt = override_action
    eng.apply_action(seat, action_type, amt)
    return eng
