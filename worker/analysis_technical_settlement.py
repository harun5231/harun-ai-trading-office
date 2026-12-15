"""Atomic non-executing settlement after official technical terminal evidence.

The envelope and terminal entry must come only from the authenticated native
custody read. A caller-supplied descriptor is not executable authority.
"""
from __future__ import annotations

import json

from .analysis_continuation import active_grant, _body, _known_grant_source
from .analysis_response_recovery import SCHEMA, _row, _snapshot, finite, need, sha, wire
from .analysis_technical_terminal import (
    _validate_native_evidence, validate_technical_terminal,
)
from .futures_top50 import WIDTH, verify_snapshot

PHASE = "TECHNICAL_NOEXEC"
STATE = "ANALYSIS_TECHNICAL_CONTINUATION_NOEXEC"
GRANT_STATE = "TECHNICAL_TERMINAL_NOEXEC"
OUTCOME = "TECHNICAL_NOEXEC"
UNVERIFIED = "ANALYSIS_TECHNICAL_SETTLEMENT_UNVERIFIED"
MODE = "TOP50_V1"


def _assert(ok):
    need(ok, UNVERIFIED)


def _journal(db, operation):
    if not db.execute("""SELECT 1 FROM sqlite_master WHERE type='table'
            AND name='analysis_response_recoveries'""").fetchone():
        return None
    return _row(db, "analysis_response_recoveries", "operation", operation)


def _pending_ordinal(db, grant_id):
    row = db.execute("""SELECT sequence,state,response,recorded_at FROM analysis_continuation_returns
        WHERE grant_id=? ORDER BY sequence DESC LIMIT 1""", (grant_id,)).fetchone()
    return dict(row) if row is not None else None


def _no_intent(db, operation):
    return db.execute("SELECT 1 FROM order_intents WHERE candidate_id=? OR id=?",
                      (operation, operation)).fetchone() is None


def _rank(db, cycle, operation, *, pending, outcome=OUTCOME):
    operation_row = json.loads(cycle["data"])
    binding = operation_row.get("top50_rank")
    # After advancing, the same cycle row may hold a newer live rank.
    # Resolve the historic binding from the immutable daily anchor instead.
    anchor = db.execute("SELECT * FROM robot_cycles WHERE day=? ORDER BY entry_epoch,rowid LIMIT 1",
                        (cycle["day"],)).fetchone()
    _assert(anchor is not None)
    anchor = dict(anchor)
    context = json.loads(anchor["data"]).get("top50_day")
    retries = context.get("technical_retries", {}) if type(context) is dict else {}
    if isinstance(context, dict) and "completed_rounds" in context:
        from .top50_screening import _round_view
        selected = _round_view(context, cycle["id"])
        # Archived outcomes can be verified, never resumed as live grants.
        _assert(not pending or selected is context)
        context = selected
    _assert(type(context) is dict and context.get("mode") == MODE and type(context.get("bindings")) is dict
             and type(context.get("outcomes")) is dict and type(context.get("next_idx")) is int
             and 0 <= context["next_idx"] <= WIDTH
             and set(context["outcomes"]) == {str(i) for i in range(1, context["next_idx"] + 1)})
    snapshot = verify_snapshot(context["snapshot"], cycle["day"])
    matches = [(k, v) for k, v in context["bindings"].items() if type(v) is dict
               and v.get("operation") == operation]
    retry_cycle = None
    if not matches and not pending and outcome == OUTCOME:
        # A superseded NOT_SENT remains auditable but owns no executable cursor.
        from .top50_screening import EPOCHS_PER_ROUND, RETRY_EPOCH
        epoch = cycle["entry_epoch"]
        retry_cycle = cycle["day"] + ":robot-v9:" + str(epoch - epoch % EPOCHS_PER_ROUND + RETRY_EPOCH)
        _assert(cycle["id"] != retry_cycle and type(retries) is dict)
        matches = [(k, retries[v["operation"]]) for k, v in context["bindings"].items()
                   if type(v) is dict and v.get("cycle") == retry_cycle
                   and retries.get(v["operation"], {}).get("operation") == operation]
    _assert(len(matches) == 1)
    key, value = matches[0]
    n = value.get("rank")
    _assert(type(n) is int and 1 <= n <= WIDTH and key == str(n))
    symbol = snapshot["ranking"][n - 1][0]
    expected = dict(cycle=cycle["id"], day=cycle["day"], rank=n, symbol=symbol,
                    operation=cycle["id"] + ":analysis-v9:" + symbol, sha=snapshot["sha"])
    _assert(value == expected and operation == expected["operation"])
    if retry_cycle:
        _assert(context["next_idx"] >= n - 1 and context["bindings"][key] == dict(
            expected, cycle=retry_cycle, operation=retry_cycle + ":analysis-v9:" + symbol))
        return expected, anchor, None
    if pending or context["next_idx"] == n - 1:
        _assert(binding == expected and context["next_idx"] == n - 1)
    else:
        _assert(context["next_idx"] >= n and context["outcomes"][key] == outcome)
    return expected, anchor, context["next_idx"]


def _validate_terminal_rows(db, operation, old, old_grant, committed, *, state=STATE, grant_state=GRANT_STATE):
    cycle_id = old["robot_cycles"]["id"]
    current = _snapshot(db, operation, cycle_id)
    old_api = old["api_requests"]; old_job = old["robot_jobs"]; old_candidate = old["robot_candidates"]
    new_candidate = (dict(old_candidate, failure_code=state) if old_candidate is not None else None)
    _assert(current["api_requests"] == dict(old_api, state=state, failure_code=state)
             and current["robot_jobs"] == dict(old_job, state="REQUEST_REJECTED")
             and current["robot_candidates"] == new_candidate
             and current["research_browser_requests"] == old["research_browser_requests"]
             and current["research_browser_responses"] is None and _no_intent(db, operation)
             and _row(db, "analysis_continuation_grants", "grant_id", old_grant["grant_id"])
                 == dict(old_grant, state=grant_state, updated=committed)
             and active_grant(db, operation) is None)
    return current


def _readback(provider, operation, journal, *, required_binding=None):
    db = provider.db
    _assert(journal is not None and journal["phase"] == PHASE
             and finite(journal["created"]) and journal["updated"] == journal["created"]
             and journal["proof_sha256"] == sha(journal["proof"]))
    document = json.loads(journal["proof"])
    old = json.loads(journal["preimage"])
    _assert(set(document) == {"format", "validated", "envelope", "terminal_entry", "binding",
                              "grant_row", "unknown_return", "chart_max_age"}
             and document["format"] == "NATIVE_TECHNICAL_TERMINAL_SETTLEMENT_V1"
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
    verified = _validate_native_evidence(provider, document["envelope"], document["terminal_entry"],
        payload, old["api_requests"], grant_row, grant, source, audit, old, journal["created"])
    _assert(verified == document["validated"])
    current = _validate_terminal_rows(db, operation, old, grant_row, journal["created"])
    binding, _, cursor = _rank(db, current["robot_cycles"], operation, pending=False)
    _assert(binding == document["binding"] and (required_binding is None or binding == required_binding))
    return verified, binding, cursor, document


def technical_terminal_outcome(provider, binding):
    """Read back the proof for the pending exact Top 50 rank; never advance it."""
    journal = _journal(provider.db, binding["operation"])
    api = _row(provider.db, "api_requests", "operation", binding["operation"])
    if (journal is None or journal["phase"] != PHASE) and (api is None or api["state"] != STATE):
        return None
    from .analysis_mini_unknown_settlement import PHASE as MINI_UNKNOWN_PHASE, NO_PROGRESS_PHASE, settled_outcome
    if journal is not None and journal["phase"] in (MINI_UNKNOWN_PHASE, NO_PROGRESS_PHASE):
        return settled_outcome(provider, binding, journal)
    verified, checked, cursor, _ = _readback(provider, binding["operation"], journal,
                                             required_binding=binding)
    _assert(verified["provider_delivery_outcome"] == "UNKNOWN")
    return OUTCOME if cursor == checked["rank"] - 1 else None


def settle_technical_terminal(provider, envelope, terminal_entry, *, now, permitted):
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
        _assert(document["envelope"] == envelope and document["terminal_entry"] == terminal_entry)
        return verified
    verified = validate_technical_terminal(provider, envelope, terminal_entry, now=now)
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
    raw = wire(dict(format="NATIVE_TECHNICAL_TERMINAL_SETTLEMENT_V1", validated=verified,
                    envelope=envelope, terminal_entry=terminal_entry, binding=binding,
                    grant_row=grant_row, unknown_return=audit, chart_max_age=provider.chart_max_age))
    _commit_terminal_noexec(provider, operation, before, grant_row, audit, binding, anchor,
                            raw, phase=PHASE, now=now, permitted=permitted)
    return verified


def _commit_terminal_noexec(provider, operation, before, grant_row, audit, binding, anchor,
                            raw, *, phase, now, permitted):
    db = provider.db
    cycle_id = before["robot_cycles"]["id"]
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
            (operation, grant_row["request_sha256"], sha(raw), raw, preimage, phase, now, now))
        _assert(db.execute("""UPDATE api_requests SET state=?,failure_code=? WHERE operation=?
                   AND body_hash=? AND state='PENDING' AND output IS NULL AND attempts=1""",
                   (STATE, STATE, operation, grant_row["request_sha256"])).rowcount == 1)
        _assert(db.execute("""UPDATE robot_jobs SET state='REQUEST_REJECTED'
                   WHERE operation=? AND cycle=? AND state='PENDING'""",
                   (operation, cycle_id)).rowcount == 1)
        if before["robot_candidates"] is not None:
            _assert(db.execute("""UPDATE robot_candidates SET failure_code=?
                        WHERE id=? AND cycle=? AND status='REJECTED' AND plan IS NULL""",
                        (STATE, operation, cycle_id)).rowcount == 1)
        _assert(db.execute("""UPDATE analysis_continuation_grants SET state=?,updated=? WHERE grant_id=?
                   AND state=? AND result IS ? AND updated=?""",
                   (GRANT_STATE, now, grant_row["grant_id"], grant_row["state"], grant_row["result"],
                    grant_row["updated"])).rowcount == 1)
        _validate_terminal_rows(db, operation, before, grant_row, now)
        _assert(permitted() is True)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
