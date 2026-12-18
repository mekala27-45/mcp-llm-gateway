"""Hash-chained audit receipts for gateway tool call decisions.

Every decision the gateway makes is appended as one entry. Each entry hashes
its own fields together with the hash of the entry before it, so editing,
dropping, or reordering an entry breaks every hash after it and verification
says where. The chain proves the entries it is given are the ones that were
written, in order. It cannot prove nothing was cut off the end, so the head
hash in the exported summary is the value to anchor somewhere append-only.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

DECISIONS = ("forwarded", "denied", "rejected", "unauthenticated")
GENESIS_HASH = "0" * 64
MAX_FIELD_CHARS = 256
MAX_REASON_CHARS = 512


@dataclass(frozen=True)
class AuditEntry:
    """One gateway decision, sealed against the entry before it."""

    sequence: int
    timestamp: str
    caller: str
    tool: str
    decision: str
    reason: str
    previous_hash: str
    entry_hash: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "timestamp": self.timestamp,
            "caller": self.caller,
            "tool": self.tool,
            "decision": self.decision,
            "reason": self.reason,
            "previous_hash": self.previous_hash,
            "entry_hash": self.entry_hash,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AuditEntry:
        """Rebuild an entry from exported data, refusing anything malformed."""
        expected = {
            "sequence",
            "timestamp",
            "caller",
            "tool",
            "decision",
            "reason",
            "previous_hash",
            "entry_hash",
        }
        if set(data) != expected:
            raise ValueError("audit entry must carry exactly the exported fields")
        sequence = data["sequence"]
        if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 1:
            raise ValueError("audit entry sequence must be a positive whole number")
        fields: dict[str, str] = {}
        for name in expected - {"sequence"}:
            value = data[name]
            if not isinstance(value, str):
                raise ValueError(f"audit entry {name} must be a string")
            fields[name] = value
        return cls(
            sequence=sequence,
            timestamp=fields["timestamp"],
            caller=fields["caller"],
            tool=fields["tool"],
            decision=fields["decision"],
            reason=fields["reason"],
            previous_hash=fields["previous_hash"],
            entry_hash=fields["entry_hash"],
        )


@dataclass(frozen=True)
class Verification:
    """The outcome of checking a chain: where it broke, if it broke."""

    ok: bool
    entries_checked: int
    failure_index: int | None = None
    reason: str | None = None


def _seal(
    sequence: int,
    timestamp: str,
    caller: str,
    tool: str,
    decision: str,
    reason: str,
    previous_hash: str,
) -> str:
    payload = json.dumps(
        {
            "sequence": sequence,
            "timestamp": timestamp,
            "caller": caller,
            "tool": tool,
            "decision": decision,
            "reason": reason,
            "previous_hash": previous_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def verify_chain(entries: Iterable[AuditEntry]) -> Verification:
    """Check sequence, links, and hashes. Any edit or reorder fails here."""
    previous_hash = GENESIS_HASH
    checked = 0
    for index, entry in enumerate(entries):
        if entry.sequence != index + 1:
            return Verification(False, checked, index, "sequence is out of order")
        if entry.previous_hash != previous_hash:
            return Verification(False, checked, index, "previous hash does not match")
        sealed = _seal(
            entry.sequence,
            entry.timestamp,
            entry.caller,
            entry.tool,
            entry.decision,
            entry.reason,
            entry.previous_hash,
        )
        if sealed != entry.entry_hash:
            return Verification(False, checked, index, "entry hash does not match its fields")
        previous_hash = entry.entry_hash
        checked += 1
    return Verification(True, checked)


def _checked_field(name: str, value: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"audit {name} must be a non-empty string")
    if len(value) > limit:
        raise ValueError(f"audit {name} is longer than {limit} characters")
    return value


class AuditLog:
    """An append-only chain of decision receipts, held in memory per process.

    The clock is injected so tests and replays are deterministic. Pass a
    timestamp to append to stamp one entry from the caller instead.
    """

    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(UTC))
        self._entries: list[AuditEntry] = []
        self._lock = threading.Lock()

    @property
    def entries(self) -> tuple[AuditEntry, ...]:
        with self._lock:
            return tuple(self._entries)

    @property
    def head_hash(self) -> str:
        with self._lock:
            return self._entries[-1].entry_hash if self._entries else GENESIS_HASH

    def append(
        self,
        caller: str,
        tool: str,
        decision: str,
        reason: str = "",
        *,
        timestamp: datetime | None = None,
    ) -> AuditEntry:
        """Seal one decision onto the chain and return its receipt."""
        caller = _checked_field("caller", caller, MAX_FIELD_CHARS)
        tool = _checked_field("tool", tool, MAX_FIELD_CHARS)
        if decision not in DECISIONS:
            raise ValueError(f"audit decision must be one of {', '.join(DECISIONS)}")
        if not isinstance(reason, str) or len(reason) > MAX_REASON_CHARS:
            raise ValueError(f"audit reason must be a string of at most {MAX_REASON_CHARS}")
        stamp = timestamp if timestamp is not None else self._clock()
        if stamp.tzinfo is None:
            raise ValueError("audit timestamp must carry a timezone")
        rendered = stamp.astimezone(UTC).isoformat(timespec="microseconds")
        with self._lock:
            sequence = len(self._entries) + 1
            previous_hash = self._entries[-1].entry_hash if self._entries else GENESIS_HASH
            entry = AuditEntry(
                sequence=sequence,
                timestamp=rendered,
                caller=caller,
                tool=tool,
                decision=decision,
                reason=reason,
                previous_hash=previous_hash,
                entry_hash=_seal(sequence, rendered, caller, tool, decision, reason, previous_hash),
            )
            self._entries.append(entry)
            return entry

    def verify(self) -> Verification:
        return verify_chain(self.entries)

    def export_entries(self) -> list[dict[str, Any]]:
        """Every receipt as plain data, ready to store or ship as JSON."""
        return [entry.as_dict() for entry in self.entries]

    def export_summary(self) -> dict[str, Any]:
        """Counts by decision and by tool, plus the head hash to anchor."""
        entries = self.entries
        by_decision = Counter(entry.decision for entry in entries)
        by_tool = Counter(entry.tool for entry in entries)
        return {
            "total": len(entries),
            "by_decision": {name: by_decision[name] for name in sorted(by_decision)},
            "by_tool": {name: by_tool[name] for name in sorted(by_tool)},
            "head_hash": entries[-1].entry_hash if entries else GENESIS_HASH,
            "verified": verify_chain(entries).ok,
        }

    @classmethod
    def from_entries(
        cls,
        entries: Iterable[AuditEntry],
        clock: Callable[[], datetime] | None = None,
    ) -> AuditLog:
        """Reload exported receipts, refusing a chain that does not verify."""
        loaded = list(entries)
        result = verify_chain(loaded)
        if not result.ok:
            raise ValueError(
                f"audit chain fails verification at index {result.failure_index}: {result.reason}"
            )
        log = cls(clock)
        log._entries = loaded
        return log
