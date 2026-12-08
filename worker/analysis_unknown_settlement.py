"""Atomic UNKNOWN expiry using authenticated native idle observations.

Only the coordinator may invoke this with the official browser broker
observations over the existing actor gate. Nothing here sends or executes.
"""
from __future__ import annotations

import json
from .analysis_continuation import active_grant, _body, _known_grant_source
from .analysis_response_recovery import SCHEMA, _row, _snapshot, digest, finite, sha, wire
from .analysis_technical_settlement import (
    _assert, _journal, _no_intent, _pending_ordinal, _rank, _validate_terminal_rows,
)
from .analysis_unknown_expiry import _check_idle_evidence, validate_unknown_expiry

PHASE = "CONTINUATION_UNKNOWN_EXPIRY_NOEXEC"
STATE = "ANALYSIS_CONTINUATION_UNKNOWN_EXPIRED_NOEXEC"
GRANT_STATE = "CONTINUATION_UNKNOWN_EXPIRY_NOEXEC"
OUTCOME = "UNKNOWN_NOEXEC"


def _readback(provider, operation, journal, *, required_binding=None):
    db = provider.db
    _assert(journal is not None and journal["phase"] == PHASE
             and finite(journal["created"]) and journal["updated"] == journal["created"]
             and journal["proof_sha256"] == sha(journal["proof"]))
    document = json.loads(journal["proof"])
    old = json.loads(journal["preimage"])
    _assert(set(document) == {"format", "validated", "envelope", "first_idle", "latest_idle", "actor_epoch", "binding",
                              "grant_row", "unknown_return", "chart_max_age"}
             and document["format"] == "NATIVE_UNKNOWN_EXPIRY_SETTLEMENT_V1"
             and document["chart_max_age"] == provider.chart_max_age
             and type(document["validated"]) is dict
             and document["validated"]["operation"] == operation
             and document["validated"]["preimage_sha256"] == sha(journal["preimage"]))
    grant_row = document["grant_row"]; grant = json.loads(grant_row["grant"])
    audit = document["unknown_return"]
    _assert(grant_row["state"] == "UNKNOWN" and grant_row["result"] is None
             and grant_row["grant_id"] == grant["grant_id"] and grant_row["operation"] == operation
             and audit["state"] == "UNKNOWN" and audit["response"] is None
             and audit["recorded_at"] == grant_row["updated"]
             and _pending_ordinal(db, grant["grant_id"]) == audit)
    payload, _ = _body(provider, operation)
    _assert(payload["request_sha256"] == journal["request_sha256"] == grant_row["request_sha256"])
    source = _known_grant_source(db, grant_row, grant)
    _assert(grant["expires_at"] == grant["started_at"] + 900
             and grant["started_at"] <= audit["recorded_at"] <= journal["created"]
             and document["actor_epoch"] == document["first_idle"]["actor_epoch"] == document["latest_idle"]["actor_epoch"]
             and old["api_requests"]["state"] == "PENDING" and old["api_requests"]["output"] is None
             and old["api_requests"]["failure_code"] == "NEUROBRO_BROWSER_OUTCOME_UNKNOWN")
    _check_idle_evidence(provider, document["envelope"], document["first_idle"], document["latest_idle"],
        payload, old["api_requests"], grant, source, audit, journal["created"], document["actor_epoch"])
    verified = {"operation": operation, "request_sha256": payload["request_sha256"],
        "grant_id": grant["grant_id"], "unknown_return_sequence": audit["sequence"],
        "terminal_reason": "CONTINUATION_UNKNOWN_EXPIRED_IDLE", "provider_delivery_outcome": "UNKNOWN",
        "rank_write_authorized": False, "preimage_sha256": sha(journal["preimage"]),
        "grant_row_sha256": sha(wire(grant_row)),
        "proof_sha256": digest(dict(first=document["first_idle"], latest=document["latest_idle"],
                                    capture_sha256=document["envelope"]["capture_sha256"]))}
    _assert(verified == document["validated"])
    current = _validate_terminal_rows(db, operation, old, grant_row, journal["created"],
                                      state=STATE, grant_state=GRANT_STATE)
    binding, _, cursor = _rank(db, current["robot_cycles"], operation, pending=False, outcome=OUTCOME)
    _assert(binding == document["binding"] and (required_binding is None or binding == required_binding))
    return verified, binding, cursor, document


def unknown_expiry_outcome(provider, binding):
    """Read back the proof for the pending exact Top 50 rank; never advance it."""
    journal = _journal(provider.db, binding["operation"])
    api = _row(provider.db, "api_requests", "operation", binding["operation"])
    if (journal is None or journal["phase"] != PHASE) and (api is None or api["state"] != STATE):
        return None
    verified, checked, cursor, _ = _readback(provider, binding["operation"], journal,
                                             required_binding=binding)
    _assert(verified["provider_delivery_outcome"] == "UNKNOWN")
    return OUTCOME if cursor == checked["rank"] - 1 else None


def settle_unknown_expiry(provider, envelope, first, latest, *, now, actor_epoch, permitted):
    """Verify once, fence old API/job/grant under one CAS transaction, retain proof.

    No canonical response row is ever created. The original UNKNOWN return
    remains unchanged. Advancing the pending rank belongs to the coordinator.
    """
    db = provider.db
    _assert(not db.in_transaction and permitted() is True)
    operation = envelope["operation"]
    previous = _journal(db, operation)
    if previous is not None:
        verified, _, _, document = _readback(provider, operation, previous)
        _assert(document["envelope"] == envelope and document["first_idle"] == first
                 and document["latest_idle"] == latest and document["actor_epoch"] == actor_epoch)
        return verified
    verified = validate_unknown_expiry(provider, envelope, first, latest, now=now, actor_epoch=actor_epoch)
    cycle_id = operation.rsplit(":analysis-v9:", 1)[0]
    before = _snapshot(db, operation, cycle_id)
    grant_row = active_grant(db, operation)
    _assert(grant_row is not None and sha(wire(grant_row)) == verified["grant_row_sha256"]
             and sha(wire(before)) == verified["preimage_sha256"] and _no_intent(db, operation))
    audit = _pending_ordinal(db, grant_row["grant_id"])
    _assert(audit is not None and audit["sequence"] == verified["unknown_return_sequence"]
             and audit["state"] == "UNKNOWN" and audit["response"] is None and audit["recorded_at"] == grant_row["updated"])
    if before["robot_candidates"] is not None:
        candidate = before["robot_candidates"]
        _assert(candidate["status"] == "REJECTED" and candidate["plan"] is None
                 and candidate["cycle"] == cycle_id and candidate["symbol"] == before["robot_jobs"]["symbol"])
    binding, anchor, _ = _rank(db, before["robot_cycles"], operation, pending=True)
    raw = wire(dict(format="NATIVE_UNKNOWN_EXPIRY_SETTLEMENT_V1", validated=verified,
                    envelope=envelope, first_idle=first, latest_idle=latest, actor_epoch=actor_epoch, binding=binding,
                    grant_row=grant_row, unknown_return=audit, chart_max_age=provider.chart_max_age))
    preimage = wire(before)
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute(SCHEMA)
        _assert(permitted() is True and _journal(db, operation) is None
                 and _snapshot(db, operation, cycle_id) == before
                 and active_grant(db, operation) == grant_row and _no_intent(db, operation)
                 and _pending_ordinal(db, grant_row["grant_id"]) == audit
                 and not db.execute("""SELECT 1 FROM robot_jobs WHERE cycle=? AND rowid>
                     (SELECT rowid FROM robot_jobs WHERE operation=?)""", (cycle_id, operation)).fetchone()
                 and _rank(db, before["robot_cycles"], operation, pending=True)[:2] == (binding, anchor))
        db.execute("INSERT INTO analysis_response_recoveries VALUES(?,?,?,?,?,?,?,?)",
            (operation, verified["request_sha256"], sha(raw), raw, preimage, PHASE, now, now))
        _assert(db.execute("""UPDATE api_requests SET state=?,failure_code=? WHERE operation=?
                   AND body_hash=? AND state='PENDING' AND output IS NULL AND attempts=1""",
                   (STATE, STATE, operation, verified["request_sha256"])).rowcount == 1)
        _assert(db.execute("""UPDATE robot_jobs SET state='REQUEST_REJECTED'
                   WHERE operation=? AND cycle=? AND state='PENDING'""",
                   (operation, cycle_id)).rowcount == 1)
        if before["robot_candidates"] is not None:
            _assert(db.execute("""UPDATE robot_candidates SET failure_code=?
                        WHERE id=? AND cycle=? AND status='REJECTED' AND plan IS NULL""",
                        (STATE, operation, cycle_id)).rowcount == 1)
        _assert(db.execute("""UPDATE analysis_continuation_grants SET state=?,updated=? WHERE grant_id=?
                   AND state='UNKNOWN' AND result IS NULL AND updated=?""",
                   (GRANT_STATE, now, grant_row["grant_id"], grant_row["updated"])).rowcount == 1)
        _validate_terminal_rows(db, operation, before, grant_row, now,
                                state=STATE, grant_state=GRANT_STATE)
        _assert(permitted() is True)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return verified
