"""Validate an actor-sealed terminal *technical* continuation, without writes.

Caller may supply the envelope and terminal entry only from an authenticated
native broker read of immutable, ownership-checked browser files. Hashes here
bind that custody to the worker's journal; hashes do not authenticate a
caller-provided file. This module does not return a setup or authorize orders.
"""
from __future__ import annotations

import copy
import json
import re

from .analysis_continuation import active_grant, _body, _known_grant_source
from .core import Review
from .analysis_response_recovery import (
    UNKNOWN_REASON, _entry, _expired_analysis_observation, _snapshot, digest,
    finite, need, sha, validate_observation, wire,
)

KIND = "NATIVE_ANALYSIS_CONTINUATION_TECHNICAL_END_V1"
STOPPED_KIND = "NATIVE_ANALYSIS_CONTINUATION_TECHNICAL_STOPPED_V1"
REASON = "NEUROBRO_INPUT_UNREADABLE"
UNVERIFIED = "ANALYSIS_TECHNICAL_TERMINAL_UNVERIFIED"
IDLE_SECONDS = 45
TERMINAL_FIELDS = frozenset({
    "schema_version", "kind", "operation", "request_sha256", "grant_id", "attempt",
    "source_observation_sha256", "capture_name", "capture_sha256", "observation_sha256",
    "reply_sha256", "receipt_files_sha256", "last_followup_sequence", "terminal_reason",
    "readback_at", "first_idle_at", "idle_rechecked_at", "exclusive_actor_read", "activity",
    "admission", "first_send", "stopped",
})
DESCRIPTOR_FIELDS = frozenset({"name", "sha256", "bytes", "value"})
STOPPED_FIELDS = frozenset({"schema_version", "kind", "operation", "request_sha256", "grant_id",
    "attempt", "admission_sha256", "first_send_sha256", "reply_sha256", "receipt_files_sha256",
    "last_followup_sequence", "terminal_reason", "stopped_at"})


def _require(ok):
    need(ok, UNVERIFIED)


def _native_file(entry, name):
    _require(type(entry) is dict and set(entry) == DESCRIPTOR_FIELDS and entry["name"] == name
             and type(entry["bytes"]) is int and 0 < entry["bytes"] <= 262144
             and type(entry["value"]) is dict)
    raw = wire(entry["value"])
    _require(len(raw.encode()) == entry["bytes"] and sha(raw) == entry["sha256"])
    return entry["value"]


def _ordered_intents(files):
    intents = {}
    _require(type(files) is dict)
    for name, entry in files.items():
        if not name.endswith(".intent.json"):
            _require(name.endswith(".complete.json"))
            continue
        value = _entry(entry)
        number = value.get("followup_sequence", 1)
        _require(type(number) is int and 1 <= number <= 64 and number not in intents)
        intents[number] = (name, value)
    _require(sorted(intents) == list(range(1, len(intents) + 1)))
    return intents


def _named_rows(proof, intents):
    """Use only names already verified by the unchanged native material validator."""
    rows = copy.deepcopy(proof["rows"])
    _require(intents and len(rows) == 2 * (len(intents) + 1))
    binding = [(0, intents[1][1]["initial_attachment_names"])] + [
        (sequence * 2, intent["followup_attachment_names"])
        for sequence, (_, intent) in sorted(intents.items())
    ]
    for i, names in binding:
        row = rows[i]
        original = row.get("attachments")
        # A legitimate observer may omit its neutral attachment projection.
        # Never repair a different nonempty projection beneath the owner hash.
        _require(original in (None, [], names))
        row["attachments"] = names
    return rows


def _validate_lineage(original, current, grant, admitted_at, attempted_at, cutoff):
    source_intents = _ordered_intents(original["receipt_files"])
    intents = _ordered_intents(current["receipt_files"])
    first = grant["next_followup_sequence"]
    _require(type(first) is int and 2 <= first <= len(intents)
             and len(source_intents) == first - 1)
    old = _named_rows(original, source_intents)
    new = _named_rows(current, intents)
    _require(new[:len(old)] == old and len(old) == first * 2
             and sha(old[-1]["text"]) == grant["reply_sha256"]
             and sha(old[-2]["text"]) == grant["latest_user_prompt_sha256"]
             and original["rendered_prompt_receipt"] == current["rendered_prompt_receipt"]
             and original["page_url"] == current["page_url"]
             and all(original["room"][key] == current["room"][key] for key in ("day", "room_id", "url"))
             and not original.get("manual_context_receipts") and not current.get("manual_context_receipts")
             and original.get("manual_context_tail") is None and current.get("manual_context_tail") is None
             and all(current["receipt_files"].get(key) == entry
                     for key, entry in original["receipt_files"].items()))
    # Compare strictly the sealed raw pair, exact canonical native prefix
    # (including verified attachment names), and immutable intent chain.
    # Neither equality to the previous prompt nor differing prose is authority.
    previous_checked = None
    for seq in range(first, len(intents) + 1):
        name, value = intents[seq]
        i = seq * 2
        checked = value["material_send_check"]["send_checked_at"]
        prior = new[i - 1]
        _require(name not in original["receipt_files"] and prior.get("role") == "assistant"
                 and prior.get("complete") is True and new[i].get("role") == "user"
                 and value["initial_reply_sha256"] == sha(prior["text"])
                 and value["initial_turns_sha256"] == digest(new[:i])
                 and value["followup_prompt_sha256"] == sha(new[i]["text"])
                 and value["previous_followup_intent_sha256"] == digest(intents[seq - 1][1])
                 and finite(checked) and admitted_at <= checked <= cutoff)
        if seq == first:
            # The native actor seals fresh material before its first Send marker.
            _require(checked <= attempted_at and attempted_at - checked <= 5)
        else:
            _require(attempted_at <= checked and previous_checked < checked)
        previous_checked = checked
    return len(intents)


def _validate_technical_terminal(provider, envelope, terminal_entry, *, now):
    """Return journal evidence for a separately reviewed terminal transaction.

    This function only reads. It cannot write a browser response, claim a Send,
    alter a grant/job or consume rank. Exactly the original UNKNOWN is retained.
    """
    db = provider.db
    _require(not db.in_transaction and finite(now) and now > 0)
    _require(type(envelope) is dict and type(terminal_entry) is dict and set(terminal_entry) == DESCRIPTOR_FIELDS)
    operation = envelope.get("operation")
    _require(type(operation) is str
             and re.fullmatch(r"\d{4}-\d{2}-\d{2}:robot-v9:(0|[1-9]\d{0,11}):analysis-v9:[A-Z0-9]{2,18}USDT", operation))
    payload, api = _body(provider, operation)
    cycle_id = operation.rsplit(":analysis-v9:", 1)[0]
    row = active_grant(db, operation)
    _require(row is not None and row["state"] == "UNKNOWN" and row["result"] is None
             and row["request_sha256"] == payload["request_sha256"])
    grant = json.loads(row["grant"])
    _require(row["grant"] == wire(grant))
    source = _known_grant_source(db, row, grant)
    audit = db.execute("""SELECT sequence,state,response,recorded_at FROM analysis_continuation_returns
        WHERE grant_id=? ORDER BY sequence DESC LIMIT 1""", (row["grant_id"],)).fetchone()
    _require(audit is not None and audit["state"] == "UNKNOWN" and audit["response"] is None
             and audit["recorded_at"] == row["updated"])
    session = _snapshot(db, operation, cycle_id)
    original = json.loads(row["preimage"])
    _require(session["api_requests"] == dict(original["api_requests"], state="PENDING")
             and session["robot_jobs"] == dict(original["robot_jobs"], state="PENDING")
             and session["research_browser_requests"] == original["research_browser_requests"]
             and session["robot_candidates"] == original["robot_candidates"]
             and session["robot_cycles"] == json.loads(row["admitted_cycle"])
             and session["robot_settings"] == original["robot_settings"]
             and session["robot_settings"]["enabled"] == 1
             and session["research_browser_responses"] is None
             and api["failure_code"] == UNKNOWN_REASON and api["output"] is None
             and not db.execute("SELECT 1 FROM order_intents WHERE candidate_id=? OR id=?", (operation, operation)).fetchone()
             and not db.execute("""SELECT 1 FROM robot_jobs WHERE cycle=? AND rowid>
                 (SELECT rowid FROM robot_jobs WHERE operation=?)""", (cycle_id, operation)).fetchone())
    _require(not db.execute("""SELECT 1 FROM sqlite_master WHERE type='table'
        AND name='analysis_response_recoveries'""").fetchone()
        or not db.execute("SELECT 1 FROM analysis_response_recoveries WHERE operation=?", (operation,)).fetchone())

    return _validate_native_evidence(provider, envelope, terminal_entry, payload, api, row,
                                     grant, source, dict(audit), session, now)


def _validate_native_evidence(provider, envelope, terminal_entry, payload, api, row,
                              grant, source, audit, session, now):
    operation = payload["operation"]
    proof = _expired_analysis_observation(envelope, payload, api["created"], now)
    basis = validate_observation(provider, envelope, payload, api["created"], now=now, repair=True)
    scope = proof["operation_scope"]
    offset = proof.get("row_offset")
    row_count = envelope.get("row_count")
    _require(type(offset) is int and offset >= 0 and type(row_count) is int
             and offset + len(proof["rows"]) == row_count
             and scope.get("initial_user") == 0 and scope.get("latest_user") == len(proof["rows"]) - 2
             and scope.get("reply_row") == len(proof["rows"]) - 1
             and scope.get("user_rows") == list(range(0, len(proof["rows"]), 2)))
    _require(basis["reason"] == REASON
             and envelope.get("last_loaded_row_role") == "assistant"
             and envelope.get("last_loaded_reply_complete") is True
             and envelope.get("last_loaded_reply_sha256") == basis["reply_sha256"]
             and proof["room_witness"].get("journal_url_matches") is True
             and not proof.get("analysis_history_absence") and not proof.get("analysis_posted_terminal"))
    source_proof = source["observation"]
    source_basis = validate_observation(provider, source, payload, api["created"],
                                       now=now, retained=True, repair=True)
    _require(all(source_basis[key] == grant[key] for key in
                 ("reply_sha256", "latest_user_prompt_sha256", "next_followup_sequence"))
             and source_proof["finished_at"] <= grant["started_at"])
    value = terminal_entry["value"]
    _require(type(value) is dict and set(value) == TERMINAL_FIELDS
             and type(value["schema_version"]) is int and value["schema_version"] == 1
             and type(value["attempt"]) is int and 1 <= value["attempt"] <= 64
             and value["kind"] == KIND and value["operation"] == operation
             and value["request_sha256"] == payload["request_sha256"]
             and value["grant_id"] == grant["grant_id"]
             and value["source_observation_sha256"] == grant["source_observation_sha256"]
             and all(value[k] == envelope[k] for k in ("capture_name", "capture_sha256", "observation_sha256"))
             and value["reply_sha256"] == basis["reply_sha256"]
             and value["terminal_reason"] == REASON and value["activity"] == "IDLE_NO_PENDING_SEND"
             and value["exclusive_actor_read"] is True
             and value["receipt_files_sha256"] == digest(proof["receipt_files"]))
    base = "analysis-continuation-" + grant["grant_id"]
    if value["attempt"] != 1:
        base += "." + str(value["attempt"])
    _native_file(terminal_entry, base + "." + envelope["capture_sha256"] + ".technical-terminal.json")
    admission = _native_file(value["admission"], base + ".admitted.json")
    sent = _native_file(value["first_send"], base + ".send-attempted.json")
    stopped = _native_file(value["stopped"], base + ".technical-stopped.json")
    _require(set(admission) == {"grant", "attempt", "previous_not_sent_sha256", "current_capture", "admitted_at"}
             and admission["grant"] == grant and admission["attempt"] == value["attempt"]
             and (admission["previous_not_sent_sha256"] is None if value["attempt"] == 1 else
                  re.fullmatch(r"[a-f0-9]{64}", admission["previous_not_sent_sha256"] or "") is not None)
             and type(admission["current_capture"]) is str
             and re.fullmatch(r"received-analysis-observation-[a-f0-9]{16}-[a-f0-9]{64}\.json", admission["current_capture"])
             and set(sent) == {"grant_id", "operation", "request_sha256", "attempted_at"}
             and all(sent[k] == value[k] for k in ("grant_id", "operation", "request_sha256")))
    _require(set(stopped) == STOPPED_FIELDS and type(stopped["schema_version"]) is int
             and stopped["schema_version"] == 1 and stopped["kind"] == STOPPED_KIND
             and stopped["admission_sha256"] == value["admission"]["sha256"]
             and stopped["first_send_sha256"] == value["first_send"]["sha256"]
             and type(stopped["attempt"]) is int and type(stopped["last_followup_sequence"]) is int
             and all(stopped[k] == value[k] for k in ("operation", "request_sha256", "grant_id",
                 "attempt", "reply_sha256", "receipt_files_sha256", "last_followup_sequence", "terminal_reason")))
    started = grant["started_at"]; expires = grant["expires_at"]; recorded = audit["recorded_at"]
    admitted_at = admission["admitted_at"]; sent_at = sent["attempted_at"]
    readback = value["readback_at"]; idle = value["first_idle_at"]; recheck = value["idle_rechecked_at"]
    stopped_at = stopped["stopped_at"]
    _require(all(finite(t) for t in (started, expires, recorded, admitted_at, sent_at, stopped_at, readback, idle, recheck))
             and expires-started == 900 and api["created"] <= started <= admitted_at <= sent_at
             and sent_at <= min(recorded, expires)
             and sent_at <= stopped_at <= readback
             and max(expires, recorded) <= readback <= idle <= proof["observed_at"] <= recheck <= proof["finished_at"]
             and recheck-idle >= IDLE_SECONDS)
    last = _validate_lineage(source_proof, proof, grant, admitted_at, sent_at, min(recorded, expires, stopped_at))
    _require(type(value["last_followup_sequence"]) is int and value["last_followup_sequence"] == last
             and basis["next_followup_sequence"] == last + 1)
    return {"kind": KIND, "operation": operation, "request_sha256": payload["request_sha256"],
            "grant_id": grant["grant_id"], "unknown_return_sequence": audit["sequence"],
            "observation_sha256": envelope["observation_sha256"],
            "terminal_sha256": terminal_entry["sha256"], "reply_sha256": basis["reply_sha256"],
            "first_followup": grant["next_followup_sequence"], "last_followup": last,
            "provider_delivery_outcome": "UNKNOWN", "terminal_reason": REASON,
            "preimage_sha256": sha(wire(session)), "grant_row_sha256": sha(wire(row))}


def validate_technical_terminal(provider, envelope, terminal_entry, *, now):
    """Fail closed on malformed evidence; return evidence only, never a transition."""
    try:
        return _validate_technical_terminal(provider, envelope, terminal_entry, now=now)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as error:
        raise Review(UNVERIFIED) from error
