import hashlib
import itertools
import json
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import httpx
import pytest
from gateway_stack import headers_for, running_stack, tool_call

from mcp_gateway.audit import GENESIS_HASH, AuditEntry, AuditLog, verify_chain

START = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def stocked() -> AuditLog:
    ticks = iter(START + timedelta(seconds=n) for n in range(10))
    log = AuditLog(clock=lambda: next(ticks))
    log.append("fp-viewer", "admin_reset_key", "denied", "code -32001")
    log.append("fp-admin", "admin_reset_key", "forwarded", "forwarded")
    log.append("fp-viewer", "get_customer_record", "forwarded", "forwarded")
    log.append("unauthenticated", "unknown", "unauthenticated", "no Authorization header")
    return log


def test_first_entry_is_sealed_against_the_genesis_hash() -> None:
    log = AuditLog(clock=lambda: START)
    entry = log.append("alice", "get_customer_record", "forwarded", "forwarded")
    canonical = (
        '{"caller":"alice","decision":"forwarded","previous_hash":"'
        + GENESIS_HASH
        + '","reason":"forwarded","sequence":1,"timestamp":"2026-12-17T12:00:00.000000+00:00",'
        '"tool":"get_customer_record"}'
    )
    assert entry.entry_hash == hashlib.sha256(canonical.encode()).hexdigest()
    assert entry.previous_hash == GENESIS_HASH
    assert log.head_hash == entry.entry_hash


def test_same_inputs_and_timestamps_give_the_same_chain() -> None:
    assert stocked().export_entries() == stocked().export_entries()


def test_each_entry_links_to_the_one_before_it() -> None:
    entries = stocked().entries
    assert [entry.sequence for entry in entries] == [1, 2, 3, 4]
    for before, after in itertools.pairwise(entries):
        assert after.previous_hash == before.entry_hash
    assert verify_chain(entries).ok
    assert verify_chain(entries).entries_checked == 4


def test_an_injected_timestamp_is_normalized_to_utc() -> None:
    log = AuditLog()
    entry = log.append(
        "alice",
        "get_customer_record",
        "forwarded",
        timestamp=datetime(2026, 12, 17, 7, 0, tzinfo=timezone(timedelta(hours=-5))),
    )
    assert entry.timestamp == "2026-12-17T12:00:00.000000+00:00"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("caller", "mallory"),
        ("tool", "get_customer_record"),
        ("decision", "forwarded"),
        ("reason", "looks fine"),
        ("timestamp", "2026-12-17T12:00:01.000000+00:00"),
    ],
)
def test_editing_any_field_breaks_verification(field: str, value: str) -> None:
    entries = list(stocked().entries)
    entries[0] = replace(entries[0], **{field: value})  # type: ignore[arg-type]
    result = verify_chain(entries)
    assert not result.ok
    assert result.failure_index == 0


def test_reordering_entries_breaks_verification() -> None:
    entries = list(stocked().entries)
    entries[1], entries[2] = entries[2], entries[1]
    result = verify_chain(entries)
    assert not result.ok
    assert result.failure_index == 1
    assert result.reason == "sequence is out of order"


def test_dropping_a_middle_entry_breaks_verification() -> None:
    entries = list(stocked().entries)
    del entries[1]
    result = verify_chain(entries)
    assert not result.ok
    assert result.failure_index == 1


def test_a_forged_link_breaks_verification() -> None:
    entries = list(stocked().entries)
    entries[2] = replace(entries[2], previous_hash=GENESIS_HASH)
    result = verify_chain(entries)
    assert not result.ok
    assert result.failure_index == 2
    assert result.reason == "previous hash does not match"


def test_export_summary_counts_by_decision_and_tool() -> None:
    log = stocked()
    summary = log.export_summary()
    assert summary["total"] == 4
    assert summary["by_decision"] == {"denied": 1, "forwarded": 2, "unauthenticated": 1}
    assert summary["by_tool"] == {
        "admin_reset_key": 2,
        "get_customer_record": 1,
        "unknown": 1,
    }
    assert summary["head_hash"] == log.head_hash
    assert summary["verified"] is True
    json.dumps(summary)


def test_empty_log_summary_anchors_on_the_genesis_hash() -> None:
    summary = AuditLog().export_summary()
    assert summary == {
        "total": 0,
        "by_decision": {},
        "by_tool": {},
        "head_hash": GENESIS_HASH,
        "verified": True,
    }


def test_exported_entries_round_trip_and_keep_appending() -> None:
    exported = stocked().export_entries()
    rebuilt = [AuditEntry.from_dict(item) for item in json.loads(json.dumps(exported))]
    log = AuditLog.from_entries(rebuilt, clock=lambda: START + timedelta(minutes=1))
    entry = log.append("fp-admin", "get_customer_record", "forwarded", "forwarded")
    assert entry.sequence == 5
    assert entry.previous_hash == rebuilt[-1].entry_hash
    assert log.verify().ok


def test_reloading_a_tampered_chain_is_refused() -> None:
    entries = list(stocked().entries)
    entries[1] = replace(entries[1], decision="denied")
    with pytest.raises(ValueError, match="fails verification at index 1"):
        AuditLog.from_entries(entries)


@pytest.mark.parametrize(
    ("caller", "tool", "decision", "reason", "message"),
    [
        (" ", "t", "forwarded", "", "caller"),
        ("a", "", "forwarded", "", "tool"),
        ("a", "t", "allowed", "", "decision"),
        ("a", "t", "forwarded", "x" * 513, "reason"),
    ],
)
def test_append_refuses_malformed_receipts(
    caller: str, tool: str, decision: str, reason: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        AuditLog(clock=lambda: START).append(caller, tool, decision, reason)


def test_append_refuses_a_naive_timestamp() -> None:
    with pytest.raises(ValueError, match="timezone"):
        AuditLog().append(
            "alice", "get_customer_record", "forwarded", timestamp=datetime(2026, 12, 17, 12, 0)
        )


@pytest.mark.parametrize(
    "data",
    [
        {"sequence": 1},
        {
            "sequence": True,
            "timestamp": "t",
            "caller": "a",
            "tool": "t",
            "decision": "forwarded",
            "reason": "",
            "previous_hash": GENESIS_HASH,
            "entry_hash": GENESIS_HASH,
        },
        {
            "sequence": 1,
            "timestamp": 7,
            "caller": "a",
            "tool": "t",
            "decision": "forwarded",
            "reason": "",
            "previous_hash": GENESIS_HASH,
            "entry_hash": GENESIS_HASH,
        },
    ],
)
def test_from_dict_refuses_malformed_exports(data: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="audit entry"):
        AuditEntry.from_dict(data)


def test_a_gateway_decision_lands_on_the_chain_as_a_log_receipt(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="mcp_gateway.audit")
    with running_stack() as stack:
        body = tool_call("admin_reset_key", key_id="key-1")
        token = stack.token("viewer")
        response = httpx.post(stack.url, json=body, headers=headers_for(token, body))
    assert response.status_code == 403
    fields = [r.__dict__["fields"] for r in caplog.records if r.name == "mcp_gateway.audit"]
    assert len(fields) == 1
    receipt = AuditEntry.from_dict(
        {
            "sequence": fields[0]["audit_sequence"],
            "timestamp": fields[0]["audit_timestamp"],
            "caller": fields[0]["audit_caller"],
            "tool": fields[0]["audit_tool"],
            "decision": fields[0]["decision"],
            "reason": fields[0]["audit_reason"],
            "previous_hash": fields[0]["audit_previous_hash"],
            "entry_hash": fields[0]["audit_hash"],
        }
    )
    assert receipt.tool == "admin_reset_key"
    assert receipt.decision == "denied"
    assert receipt.caller == fields[0]["token_fp"]
    assert token not in json.dumps(fields)
    assert verify_chain([receipt]).ok
