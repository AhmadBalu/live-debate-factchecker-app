"""Mic Check — the debate game the studio front end expects.

The client only renders snapshots; every seat, turn, vote and point lives here.
State is in memory: a room is a party game lasting minutes, and persisting it
would add a database to a project that otherwise has none.
"""
from __future__ import annotations

import asyncio
import json
import secrets
import string
import time
import uuid
from typing import Any

TURN_SECONDS = 90          # default; the host can change it in the lobby
TURN_CHOICES = (45, 90, 150)
MAX_SEATS = 4
ROOM_TTL = 6 * 3600          # a room nobody touches for six hours is forgotten
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no I/O/0/1 — read aloud


def _code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))


class GameError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


class Player:
    def __init__(self, name: str, seat: int | None = None):
        self.id = uuid.uuid4().hex[:10]
        self.token = secrets.token_urlsafe(24)
        self.name = name[:32]
        self.seat = seat
        self.team = ""
        self.points = 0
        self.vote: str | None = None
        self.end_vote = False
        self.requested = False
        self.last_seen = time.time()
        self.phrases: list[str] = []

    def public(self) -> dict:
        return {
            "id": self.id, "name": self.name, "seat": self.seat, "team": self.team,
            "points": self.points, "vote": self.vote, "endVote": self.end_vote,
            "requested": self.requested, "online": time.time() - self.last_seen < 20,
        }

    def member(self, code: str) -> dict:
        return {"id": self.id, "token": self.token, "code": code, "name": self.name}


class Room:
    def __init__(self, name: str, owner_name: str, theme: str):
        self.code = _code()
        self.name = name[:64] or "Debate room"
        self.theme = "vhs" if theme == "vhs" else "studio"
        self.mode = "solo"
        self.phase = "lobby"           # lobby -> live -> ended
        self.players: dict[str, Player] = {}
        self.receipts: list[dict] = []
        self.turn: dict | None = None
        self.updated = time.time()
        self.turn_seq = 0
        self.turn_seconds = TURN_SECONDS
        owner = Player(owner_name or "Host", seat=0)
        owner.team = "A"
        self.players[owner.id] = owner
        self.owner = owner.id

    # ---------------------------------------------------------------- helpers
    def seats(self) -> list[Player]:
        return sorted([p for p in self.players.values() if p.seat is not None],
                      key=lambda p: p.seat)

    def player(self, pid: str) -> Player:
        p = self.players.get(pid)
        if not p:
            raise GameError("You are not in this room.", 403)
        return p

    def by_token(self, token: str) -> Player:
        for p in self.players.values():
            if secrets.compare_digest(p.token, token or ""):
                return p
        raise GameError("Your seat link expired. Join the room again.", 401)

    def free_seat(self) -> int | None:
        taken = {p.seat for p in self.players.values() if p.seat is not None}
        for i in range(MAX_SEATS):
            if i not in taken:
                return i
        return None

    def next_team(self) -> str:
        a = len([p for p in self.players.values() if p.team == "A" and p.seat is not None])
        b = len([p for p in self.players.values() if p.team == "B" and p.seat is not None])
        return "A" if a <= b else "B"

    # ------------------------------------------------------------------ turn
    def start(self) -> None:
        seated = self.seats()
        if len(seated) < 2:
            raise GameError("Seat at least two debaters first.")
        if self.mode == "teams":
            if len({p.team for p in seated if p.team}) < 2:
                raise GameError("Put at least one debater on each team.")
        self.phase = "live"
        self._begin_turn(seated[0])

    def _begin_turn(self, p: Player) -> None:
        self.turn_seq += 1
        seated = self.seats()
        idx = [i for i, s in enumerate(seated) if s.id == p.id]
        nxt = seated[(idx[0] + 1) % len(seated)] if idx else seated[0]
        self.turn = {
            "id": f"t{self.turn_seq}", "player": p.id,
            "endsAt": int((time.time() + self.turn_seconds) * 1000),
            "next": nxt.id, "phrases": [],
        }

    def tick(self) -> None:
        """Advance the turn when the clock runs out. Purely lazy — no threads."""
        if self.phase != "live" or not self.turn:
            return
        if time.time() * 1000 >= self.turn["endsAt"]:
            self.advance(check_current=True)

    def advance(self, check_current: bool = False) -> None:
        seated = self.seats()
        if not seated:
            self.phase = "ended"
            return
        cur = self.turn["player"] if self.turn else None
        if check_current and cur:
            self._close_turn(cur)
        ids = [p.id for p in seated]
        # a player who closed their laptop must not hold the room hostage
        online = [p.id for p in seated if time.time() - p.last_seen < 20]
        pool = online or ids
        if cur in pool and len(pool) > 1:
            nxt = pool[(pool.index(cur) + 1) % len(pool)]
        elif cur in pool:
            nxt = cur
        else:
            nxt = pool[(ids.index(cur) + 1) % len(ids)] if cur in ids else pool[0]
        self._begin_turn(self.players[nxt])

    def _close_turn(self, pid: str) -> None:
        """A turn that produced no phrase still leaves a receipt: an empty one."""
        if not self.turn:
            return
        p = self.players.get(pid)
        if not p:
            return
        spoken = [x for x in self.turn.get("phrases", [])]
        if not spoken:
            self.receipts.append({
                "id": f"r{self.turn['id']}", "name": p.name, "claim": "",
                "status": "passed", "verdict": None, "explanation": "",
                "sources": [],
            })

    # ----------------------------------------------------------------- state
    def state(self, viewer: Player) -> dict:
        self.tick()
        return {
            "code": self.code, "name": self.name, "theme": self.theme,
            "mode": self.mode, "phase": self.phase, "owner": self.owner,
            "turnSeconds": self.turn_seconds,
            "now": int(time.time() * 1000),
            "players": [p.public() for p in self.players.values()],
            "turn": self.turn if self.phase == "live" else None,
            "receipts": self.receipts[-40:],
        }


class Registry:
    def __init__(self) -> None:
        self.rooms: dict[str, Room] = {}
        self.lock = asyncio.Lock()

    def sweep(self) -> None:
        now = time.time()
        for code, r in list(self.rooms.items()):
            if now - r.updated > ROOM_TTL:
                self.rooms.pop(code, None)

    def create(self, name: str, owner: str, theme: str) -> Room:
        self.sweep()
        for _ in range(20):
            r = Room(name, owner, theme)
            if r.code not in self.rooms:
                self.rooms[r.code] = r
                return r
        raise GameError("Could not allocate a room code, try again.", 503)

    def get(self, code: str) -> Room:
        r = self.rooms.get((code or "").upper())
        if not r:
            raise GameError("This room is no longer available.", 404)
        r.updated = time.time()
        return r


REGISTRY = Registry()


# --------------------------------------------------------------------- actions
def apply_action(room: Room, me: Player, action: str, body: dict,
                 launch_verify) -> dict:
    """Mutate the room. `launch_verify(receipt, phrase, player)` starts a check."""
    host = me.id == room.owner

    if action == "request":
        if me.seat is not None:
            return room.state(me)
        if room.free_seat() is None:
            raise GameError("All four mics are taken.")
        me.requested = True
        return room.state(me)

    if action == "cancel":
        me.requested = False
        return room.state(me)

    if action == "approve":
        if not host:
            raise GameError("Only the host can approve mics.", 403)
        target = room.player(body.get("target", ""))
        seat = room.free_seat()
        if seat is None:
            raise GameError("All four mics are taken.")
        target.seat = seat
        target.requested = False
        target.team = room.next_team() if room.mode == "teams" else ""
        return room.state(me)

    if action == "remove":
        if not host:
            raise GameError("Only the host can remove a mic.", 403)
        target = room.player(body.get("target", ""))
        if target.id == room.owner:
            raise GameError("The host keeps their mic.")
        target.seat = None
        target.requested = False
        target.team = ""
        if room.phase == "live" and room.turn and room.turn["player"] == target.id:
            room.advance()
        return room.state(me)

    if action == "mode":
        if not host:
            raise GameError("Only the host can change the mode.", 403)
        value = body.get("value")
        if value not in ("solo", "teams"):
            raise GameError("Unknown mode.")
        room.mode = value
        for i, p in enumerate(room.seats()):
            p.team = ("A" if i % 2 == 0 else "B") if value == "teams" else ""
        return room.state(me)

    if action == "team":
        if not host:
            raise GameError("Only the host can move players.", 403)
        target = room.player(body.get("target", ""))
        target.team = "B" if body.get("value") == "B" else "A"
        return room.state(me)

    if action == "turnLength":
        if not host:
            raise GameError("Only the host can change the turn length.", 403)
        if room.phase != "lobby":
            raise GameError("Turn length is fixed once the debate starts.")
        try:
            value = int(body.get("value"))
        except (TypeError, ValueError):
            raise GameError("Pick 45, 90 or 150 seconds.")
        if value not in TURN_CHOICES:
            raise GameError("Pick 45, 90 or 150 seconds.")
        room.turn_seconds = value
        return room.state(me)

    if action == "theme":
        if host:
            value = body.get("value")
            if value in ("studio", "vhs"):
                room.theme = value
        return room.state(me)

    if action == "start":
        if not host:
            raise GameError("Only the host can start.", 403)
        if room.phase != "lobby":
            raise GameError("This debate already started.")
        room.start()
        return room.state(me)

    if action in ("phrase", "discard", "endTurn"):
        turn = room.turn
        if room.phase != "live" or not turn:
            raise GameError("The debate is not live.")
        if turn["player"] != me.id:
            raise GameError("It is not your turn.", 409)

        if action == "phrase":
            room.tick()
            if room.turn is not turn:
                raise GameError("This turn has ended.", 409)
            text = str(body.get("value", "")).strip()[:1200]
            if not text:
                raise GameError("Type or say something first.")
            pid = str(body.get("phraseId") or uuid.uuid4().hex)[:64]
            if any(x["id"] == pid for x in turn["phrases"]):
                return room.state(me)
            # what the speaker said just before, so "so that's not..." resolves to
            # the thing it refers to instead of being checked as a dangling fragment
            context = " ".join(x["text"] for x in turn["phrases"])[-600:]
            turn["phrases"].append({"id": pid, "text": text})
            receipt = {"id": f"r{pid}", "name": me.name, "claim": text,
                       "status": "checking", "verdict": None,
                       "explanation": "", "sources": []}
            room.receipts.append(receipt)
            launch_verify(receipt, text, me, context)
            return room.state(me)


        if action == "discard":
            pid = str(body.get("phraseId") or "")
            turn["phrases"] = [x for x in turn["phrases"] if x["id"] != pid]
            room.receipts = [r for r in room.receipts if r["id"] != f"r{pid}"]
            return room.state(me)

        if action == "endTurn":
            room._close_turn(me.id)
            room.advance()
            return room.state(me)

    if action == "vote":
        if me.seat is not None:
            raise GameError("Debaters cannot vote.", 403)
        target = body.get("target")
        me.vote = None if me.vote == target else room.player(str(target)).id
        return room.state(me)

    if action == "endVote":
        me.end_vote = str(body.get("value")) == "on"
        return room.state(me)

    if action == "forceEnd":
        if not host:
            raise GameError("Only the host can end the room.", 403)
        if room.turn:
            room._close_turn(room.turn["player"])
        room.phase = "ended"
        room.turn = None
        return room.state(me)

    raise GameError(f"Unknown action: {action}")
