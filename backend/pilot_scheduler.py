"""Fair, bounded scheduling of background personal-data collection.

One worker serializes batches. A successful OAuth callback can wake it without
creating an unbounded thread per login; startup and periodic scans recover jobs
lost on a restart. The actual collector remains responsible for CCP cache,
rate-limit and per-character error pauses, token validation and locking.
"""
from __future__ import annotations

import heapq
import json
import threading
import time
from collections import deque

from .config import Settings
from .db import Database
from .pilot_catalog import PILOT_DETAILS, PILOT_MODULES
from . import pilot_sync

SCAN_SECONDS = 60.0
FIRST_PASS_SECONDS = 2.0
BACKLOG_SECONDS = 5.0
BATCH_GAP_SECONDS = 1.0


def first_pass_pending(db: Database, character_id: int) -> bool | None:
    """None means removed/disabled; otherwise accelerate only unpaused work."""
    now = int(time.time())
    with db.connection() as conn:
        auth = conn.execute('SELECT state,scopes FROM pilot_authorizations WHERE character_id=?', (character_id,)).fetchone()
        cooldown = conn.execute("SELECT value FROM app_metadata WHERE key='esi_cooldown_until'").fetchone()
        pause = conn.execute('SELECT value FROM app_metadata WHERE key=?', (f'pilot_error_pause:{character_id}',)).fetchone()
        states = {row['module'] for row in conn.execute('SELECT module FROM pilot_snapshots WHERE character_id=?', (character_id,))}
    if not auth or auth['state'] != 'ready':
        return None
    if (cooldown and int(cooldown['value']) > now) or (pause and int(pause['value']) > now):
        return False
    scopes = set(json.loads(auth['scopes']))
    return any(module.scope in scopes and module.key not in states for module in PILOT_MODULES.values())


def background_delay(db: Database, character_id: int) -> float | None:
    """Continue eligible mail/detail backlogs without bypassing their throttles."""
    from .pilot_details import BACKFILL_CATALOG_VERSION

    now = int(time.time())
    with db.connection() as conn:
        auth = conn.execute('SELECT state,scopes FROM pilot_authorizations WHERE character_id=?', (character_id,)).fetchone()
        if not auth or auth['state'] != 'ready':
            return None
        keys = ('esi_cooldown_until', f'pilot_error_pause:{character_id}',
                f'pilot_mail_next:{character_id}', f'pilot_detail_next:{character_id}')
        metadata = {row['key']: int(row['value']) for row in conn.execute(
            'SELECT key,value FROM app_metadata WHERE key IN (?,?,?,?)', keys)}
        if metadata.get(keys[0], 0) > now or metadata.get(keys[1], 0) > now:
            return SCAN_SECONDS
        scopes = set(json.loads(auth['scopes']))
        delays = [SCAN_SECONDS]
        if PILOT_MODULES['mail'].scope in scopes:
            mail = conn.execute('''SELECT 1 FROM pilot_history h
                                   JOIN pilot_snapshots s ON s.character_id=h.character_id AND s.module='mail'
                                       AND s.status IN ('ok','partial')
                                   LEFT JOIN pilot_mail_bodies b ON b.character_id=h.character_id AND b.mail_id=CAST(h.record_id AS INTEGER)
                                   WHERE h.character_id=? AND h.module='mail'
                                     AND (b.mail_id IS NULL OR (b.data_encrypted IS NULL AND b.next_allowed_at<=?))
                                   LIMIT 1''', (character_id, now)).fetchone()
            if mail:
                delays.append(max(BACKLOG_SECONDS, min(SCAN_SECONDS, metadata.get(keys[2], 0) - now)))
        automatic = tuple(detail.key for detail in PILOT_DETAILS.values()
                          if detail.auto and PILOT_MODULES[detail.module].scope in scopes
                          and (not detail.scope or detail.scope in scopes))
        if automatic:
            placeholders = ','.join('?' for _ in automatic)
            detail = conn.execute(f'''SELECT 1 FROM pilot_details d
                                      JOIN pilot_snapshots s ON s.character_id=d.character_id AND s.module=d.module
                                      WHERE d.character_id=? AND d.next_allowed_at<=? AND d.kind IN ({placeholders})
                                        AND s.data_encrypted IS NOT NULL AND s.status IN ('ok','partial','error')
                                      LIMIT 1''', (character_id, now, *automatic)).fetchone()
            if detail:
                delays.append(max(BACKLOG_SECONDS, min(SCAN_SECONDS, metadata.get(keys[3], 0) - now)))
            # Existing encrypted archives are scanned in bounded local batches.
            # sync_one does this even while the separate network detail is paused.
            backfill = conn.execute('''SELECT 1 FROM pilot_detail_backfills WHERE character_id=?
                                      AND catalog_version=? AND finished=0 AND next_allowed_at<=? LIMIT 1''',
                                    (character_id, BACKFILL_CATALOG_VERSION, now)).fetchone()
            if backfill:
                delays.append(BACKLOG_SECONDS)
    return min(delays)


class PilotScheduler:
    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings
        self.condition = threading.Condition()
        self.due: dict[int, float] = {}
        self.heap: list[tuple[float, int]] = []
        self.priority: deque[int] = deque()
        self.priority_set: set[int] = set()
        self.failed: set[int] = set()
        self.scan_failed = False
        self.closed = False
        self.next_batch = 0.0

    def has_error(self, character_id: int) -> bool:
        """A generic diagnostic only; never expose exceptions or private data."""
        with self.condition:
            return self.scan_failed or character_id in self.failed

    def wake(self, character_id: int) -> None:
        """Prioritize a newly authorized pilot after the database commit."""
        with self.condition:
            if self.closed:
                return
            if character_id not in self.priority_set:
                self.priority.append(character_id)
                self.priority_set.add(character_id)
            self.condition.notify()

    def close(self) -> None:
        with self.condition:
            self.closed = True
            self.condition.notify_all()

    def _schedule(self, character_id: int, when: float) -> None:
        # Caller holds condition. Coalesce work; obsolete heap entries are
        # discarded when popped, so a wake during a slow batch is not lost.
        old = self.due.get(character_id)
        if old is None or when < old:
            self.due[character_id] = when
            heapq.heappush(self.heap, (when, character_id))

    def _scan(self) -> None:
        with self.db.connection() as conn:
            chars = [row['character_id'] for row in conn.execute(
                "SELECT character_id FROM pilot_authorizations WHERE state='ready' ORDER BY character_id")]
        with self.condition:
            now = time.monotonic()
            for character_id in chars:
                if character_id not in self.due and character_id not in self.priority_set:
                    self._schedule(character_id, now)

    def _next(self, scan_at: float) -> int | None:
        with self.condition:
            while not self.closed:
                now = time.monotonic()
                if now >= scan_at:
                    return None
                if now < self.next_batch:
                    self.condition.wait(min(self.next_batch, scan_at) - now)
                    continue
                if self.priority:
                    character_id = self.priority.popleft()
                    self.priority_set.discard(character_id)
                    self.due.pop(character_id, None)
                    return character_id
                while self.heap and self.due.get(self.heap[0][1]) != self.heap[0][0]:
                    heapq.heappop(self.heap)
                if self.heap and self.heap[0][0] <= now:
                    when, character_id = heapq.heappop(self.heap)
                    if self.due.get(character_id) == when:
                        del self.due[character_id]
                        return character_id
                    continue
                wait_until = min(scan_at, self.heap[0][0]) if self.heap else scan_at
                self.condition.wait(max(0.0, wait_until - now))
            return None

    def run(self) -> None:
        scan_at = 0.0
        while True:
            with self.condition:
                if self.closed:
                    return
            if time.monotonic() >= scan_at:
                try:
                    self._scan()
                    with self.condition:
                        self.scan_failed = False
                except Exception:
                    # Do not log private identifiers, response contents or tokens.
                    with self.condition:
                        self.scan_failed = True
                scan_at = time.monotonic() + SCAN_SECONDS
            character_id = self._next(scan_at)
            if character_id is None:
                continue
            failed = False
            try:
                pilot_sync.sync_pilot(self.db, self.settings, character_id)
                pending = first_pass_pending(self.db, character_id)
                delay = None if pending is None else FIRST_PASS_SECONDS if pending else background_delay(self.db, character_id)
            except Exception:
                # One damaged character must not starve later pilots or spin.
                failed = True
                delay = SCAN_SECONDS
            with self.condition:
                if failed:
                    self.failed.add(character_id)
                else:
                    self.failed.discard(character_id)
                self.next_batch = time.monotonic() + BATCH_GAP_SECONDS
                if not self.closed and delay is not None:
                    self._schedule(character_id, time.monotonic() + delay)
