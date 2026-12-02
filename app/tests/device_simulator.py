# app/tests/device_simulator.py
# Roadmap K2. A stand-in for the ESP32 controller: it does what the firmware must do (README section 8) and
# nothing else, so a scripted offline day can be replayed against the real backend and the firmware team has a
# readable model to follow.
#   * `device_seq`: monotonic, starts at 1, survives reboot (it is "flash"): `persist()` / `restore()`
#   * `event_id`: unique per event, stable across retries (the same event is always resent with the same id)
#   * a queue of events not yet acknowledged; `sync()` sends ALL of them and then drops what the server confirms
#     (`server_state_version`, the highest contiguous applied seq) and nothing above it
#   * LOCAL-S-n / LOCAL-G-n ids for sessions and games started while offline
#   * timestamps from the device clock, with `clock_synced` False when NTP never succeeded
# Frames from the STM32 enter through `apply_frame` (see app/billiard/docs/controller_protocol.md).
import copy
from datetime import datetime, timezone
from typing import Callable, Optional

from app.tests import rs485_reference as rs485


class DeviceSimulator:
    def __init__(self, device_id: str = "BILLIARD-CONTROLLER-01", addr_to_table: Optional[dict[int, int]] = None,
                 clock_synced: bool = True):
        self.device_id = device_id
        self.addr_to_table = addr_to_table or {1: 1}
        self.clock_synced = clock_synced
        self.seq = 0                                  # flash
        self.queue: list[dict] = []                   # flash: events the server has not confirmed
        self.local_session = 0                        # flash
        self.local_game = 0                           # flash
        self.open_sessions: dict[int, str] = {}       # table_id -> LOCAL-S-n (flash)
        self.open_games: dict[int, str] = {}          # table_id -> LOCAL-G-n (flash)
        self.table_version: dict[int, int] = {}       # RAM: last status_version seen in GET /controller/state
        self.server_state_version = 0                 # RAM: last value the server confirmed

    # ── persistence across a reboot ───────────────────────────────────────
    def persist(self) -> dict:
        keep = ("device_id", "addr_to_table", "clock_synced", "seq", "queue", "local_session", "local_game",
                "open_sessions", "open_games")
        return copy.deepcopy({k: getattr(self, k) for k in keep})

    @classmethod
    def restore(cls, flash: dict) -> "DeviceSimulator":
        sim = cls(flash["device_id"], flash["addr_to_table"], flash["clock_synced"])
        for key, value in flash.items():
            setattr(sim, key, copy.deepcopy(value))
        return sim

    # ── building events ───────────────────────────────────────────────────
    def _emit(self, event: str, table_id: int, at: datetime, data: Optional[dict] = None, *,
              session: bool = False, game: Optional[str] = None) -> dict:
        self.seq += 1
        ev = {
            "event_id": f"{self.device_id}-{self.seq}", "event": event, "device_seq": self.seq, "table_id": table_id,
            "timestamp": at.astimezone(timezone.utc).isoformat(), "clock_synced": self.clock_synced, "data": data or {},
        }
        if session and table_id in self.open_sessions:
            ev["local_session_id"] = self.open_sessions[table_id]
        if game is not None:
            ev["local_game_id"] = game
        self.queue.append(ev)
        return ev

    def heartbeat(self, table_id, at, firmware_version="1.0.0"):
        return self._emit("heartbeat", table_id, at, {"firmware_version": firmware_version})

    def session_start(self, table_id, at, package_id=None):
        self.local_session += 1
        self.open_sessions[table_id] = f"LOCAL-S-{self.local_session}"
        return self._emit("session_start", table_id, at, {"package_id": package_id} if package_id else {}, session=True)

    def session_stop(self, table_id, at, score=None):
        ev = self._emit("session_stop", table_id, at, _score(score), session=True)
        self.open_sessions.pop(table_id, None)
        self.open_games.pop(table_id, None)
        return ev

    def game_start(self, table_id, at):
        self.local_game += 1
        self.open_games[table_id] = f"LOCAL-G-{self.local_game}"
        return self._emit("game_start", table_id, at, session=True, game=self.open_games[table_id])

    def score(self, table_id, at, a, b):
        return self._emit("score_change", table_id, at, {"score_a": a, "score_b": b}, session=True, game=self.open_games.get(table_id))

    def score_reset(self, table_id, at):
        return self._emit("score_reset", table_id, at, session=True, game=self.open_games.get(table_id))

    def game_end(self, table_id, at, score=None):
        ev = self._emit("game_end", table_id, at, _score(score), session=True, game=self.open_games.get(table_id))
        self.open_games.pop(table_id, None)
        return ev

    def new_game(self, table_id, at, score=None):
        finished = self.open_games.get(table_id)
        self.local_game += 1
        following = f"LOCAL-G-{self.local_game}"
        ev = self._emit("new_game", table_id, at, {**_score(score), "new_local_game_id": following}, session=True, game=finished)
        self.open_games[table_id] = following
        return ev

    def time_extend(self, table_id, at, minutes):
        return self._emit("time_extend", table_id, at, {"minutes": minutes}, session=True)

    def table_status(self, table_id, at, status):
        data = {"status": status, "expected_version": self.table_version.get(table_id, 0)}
        return self._emit("table_status", table_id, at, data)

    def device_error(self, table_id, at, code, message=None):
        return self._emit("device_error", table_id, at, {"code": code, **({"message": message} if message else {})})

    def button(self, table_id, at, action):
        ev = self._emit("button_press", table_id, at, {"action": action}, session=True, game=self.open_games.get(table_id))
        if action == "new_game":                       # the button is the same as a new_game event: same local ids
            self.local_game += 1
            ev["data"]["new_local_game_id"] = f"LOCAL-G-{self.local_game}"
            self.open_games[table_id] = ev["data"]["new_local_game_id"]
        elif action == "end_game":
            self.open_games.pop(table_id, None)
        return ev

    # ── frames from the STM32 ─────────────────────────────────────────────
    def apply_frame(self, frame: bytes, at: datetime) -> dict:
        """One valid RS485 frame -> one queued backend event. Invalid frames (bad CRC...) raise ValueError: the
        firmware drops them and does NOT ACK, so the STM32 resends the same frame counter."""
        e = rs485.frame_to_event(frame, self.addr_to_table)
        table, data = e["table_id"], e["data"]
        score = (data["score_a"], data["score_b"]) if "score_a" in data else None
        name = e["event"]
        if name == "heartbeat":
            return self.heartbeat(table, at, data["firmware_version"])
        if name == "session_start":
            return self.session_start(table, at, data.get("package_id"))
        if name == "session_stop":
            return self.session_stop(table, at, score)
        if name == "game_start":
            return self.game_start(table, at)
        if name == "score_change":
            return self.score(table, at, *score)
        if name == "score_reset":
            return self.score_reset(table, at)
        if name == "game_end":
            return self.game_end(table, at, score)
        if name == "new_game":
            return self.new_game(table, at, score)
        if name == "time_extend":
            return self.time_extend(table, at, data["minutes"])
        if name == "table_status":
            return self.table_status(table, at, data["status"])
        if name == "device_error":
            return self.device_error(table, at, data["code"])
        return self.button(table, at, data["action"])

    # ── talking to the server ─────────────────────────────────────────────
    def adopt_state(self, state: dict) -> None:
        """GET /controller/state: learn the table versions and what the server has already applied."""
        self.table_version = {t["table_id"]: t["status_version"] for t in state["tables"]}
        self._ack(state["server_state_version"])

    def sync(self, send: Callable[[dict], dict]) -> dict:
        """POST /sync with everything still queued; then drop only what the server confirms."""
        batch = {"device_id": self.device_id, "events": copy.deepcopy(self.queue)}
        result = send(batch)
        self._ack(result["server_state_version"])
        return result

    def _ack(self, version: int) -> None:
        self.server_state_version = max(self.server_state_version, version)
        self.queue = [e for e in self.queue if e["device_seq"] > self.server_state_version]


def _score(score) -> dict:
    return {"score_a": score[0], "score_b": score[1]} if score else {}


def http_sender(client, device_id: str, api_key: str) -> Callable[[dict], dict]:
    """A `send` for DeviceSimulator.sync that uses a TestClient / requests-like object with the device headers."""
    headers = {"X-Device-Id": device_id, "X-Device-Key": api_key}

    def send(batch: dict) -> dict:
        response = client.post("/billiard/controller/sync", json=batch, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()
    return send
