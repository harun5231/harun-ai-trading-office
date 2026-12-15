"""Bind an unanswered analysis to the provider's actual terminal UI."""

import hashlib
import json
import math
import os
import re

KIND = 'NATIVE_POSTED_ANALYSIS_TERMINAL_V1'
TERMINAL_UI = 'NATIVE_POSTED_ANALYSIS_PROVIDER_ERROR_V1'
IDLE_UI = 'NATIVE_POSTED_ANALYSIS_IDLE_AFTER_READBACK_V1'
IDLE_RECHECK_SECONDS = 45


def _need(condition):
    if not condition:
        raise ValueError('ANALYSIS_POSTED_TERMINAL_UNVERIFIED')


def _room(value):
    return {key: value[key] for key in ('day', 'room_id', 'url')}


def _text_sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _user_identity(row):
    # Same ASCII canonical encoding as native_daily_room.identities. The
    # worker can verify the projected user without shipping browser modules.
    content = {key: value for key, value in row.items() if key != 'attachments'}
    return _text_sha(json.dumps(content, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False))


def ended_initial_wait(entry):
    if type(entry) is not dict or type(entry.get('value')) is not dict:
        return False
    ended = entry['value']
    clock, deadline = ended.get('clock'), ended.get('deadline')
    chain = ended.get('chain')
    return (ended.get('phase') == 'INITIAL' and ended.get('accepted_reply_sha256') is None
            and ended.get('followup_intent_sha256') == [] and 'gate_failure' not in ended
            and all(type(value) in (int, float) and math.isfinite(value) for value in (clock, deadline))
            and clock >= deadline and type(chain) is list and len(chain) == 2
            and chain[-1].get('class') == 'OutcomeUnknown' and chain[-1].get('reason') is None)


def claim_history_read(root, payload):
    """Let the ended initial send reselect its room once, including after restart."""
    from .native_chart_followup import _directory
    from .native_received_analysis import canonical, native_digest

    identity = {key: payload[key] for key in ('operation', 'request_sha256')}
    name = 'posted-analysis-history-' + native_digest(identity) + '.json'
    folder = _directory(root)
    try:
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
        except FileExistsError:
            return False
        with os.fdopen(fd, 'wb') as stream:
            stream.write(canonical(identity))
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(folder)
        return True
    finally:
        os.close(folder)


def read_terminal_ui(raw, native, rendered, *, allow_idle=False):
    """Read an exact terminal error or a positively idle composer after readback."""
    locator = getattr(raw.page, 'locator', None)
    if not callable(locator):
        return None
    contract = getattr(raw, '_dom_contract', None)
    matched = locator('body').evaluate('''(body, source) => {
        const visible = node => Boolean(node.getClientRects().length)
            && getComputedStyle(node).visibility === 'visible';
        const turns = [...body.querySelectorAll(source.message)].filter(visible);
        const user = turns.at(-1)?.querySelectorAll(source.user);
        if (user?.length !== 1 || user[0].textContent !== source.rendered) return false;
        const lastUser = user[0];
        const follows = node => !node.closest(source.user)
            && Boolean(lastUser.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING);
        const label = node => node.innerText?.trim() || '';
        const errorText = 'Neurobro tidak dapat menjawab pertanyaan ini';
        const errors = [...body.querySelectorAll('p, div, span')].filter(node => visible(node)
            && follows(node) && label(node) === errorText
            && ![...node.children].some(child => visible(child) && label(child) === errorText));
        const buttons = [...body.querySelectorAll('button')].filter(visible);
        const stop = buttons.some(node => /^(?:Stop|Stop generating|Hentikan|Berhenti menghasilkan)$/i
            .test((node.getAttribute('aria-label') || node.title || label(node)).trim())
            || node.querySelector('svg.lucide-circle-stop, svg.lucide-square-stop'));
        if (stop) return false;
        if (errors.length === 1 && buttons.some(node => follows(node) && label(node) === 'Coba lagi'
            && Boolean(errors[0].compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING))) {
            return 'provider-error';
        }
        if (!source.allowIdle) return false;
        const inputs = [...body.querySelectorAll(source.composer)].filter(visible);
        const sends = [...body.querySelectorAll(source.send)].filter(node => visible(node)
            && node.matches('button') && node.querySelector('svg.lucide-arrow-up'));
        return inputs.length === 1 && inputs[0].value === '' && !inputs[0].disabled
            && inputs[0].getAttribute('aria-disabled') !== 'true' && sends.length === 1
            && (sends[0].disabled || sends[0].getAttribute('aria-disabled') === 'true') ? 'idle' : false;
    }''', {'message': native.MESSAGE, 'user': native.USER_BODY, 'rendered': rendered,
           'allowIdle': allow_idle and contract is not None, 'composer': getattr(contract, 'composer', None),
           'send': getattr(contract, 'send', None)}, timeout=4000)
    if matched == 'provider-error':
        return dict(kind=TERMINAL_UI, prompt_sha256=_text_sha(rendered))
    if matched == 'idle':
        return dict(kind=IDLE_UI, prompt_sha256=_text_sha(rendered))
    return None


def seal_terminal(capture, payload, ui):
    """Record the exact already-posted user row, without authoring an answer."""
    from .native_daily_room import identities

    rows = capture['rows']
    scope = capture['operation_scope']
    _need(scope.get('initial_user') == scope.get('latest_user') == len(rows) - 1
          and scope.get('reply_row') is None and scope.get('reply_complete') is False
          and scope.get('verified') is True and scope.get('unmatched_intents') == [])
    rendered = capture['rendered_prompt_receipt']['rendered_prompt']
    seal = dict(kind=KIND, operation=payload['operation'], request_sha256=payload['request_sha256'],
                room=_room(capture['room']), observed_at=capture['observed_at'],
                row_identities=identities(rows), rendered_prompt_sha256=_text_sha(rendered), terminal_ui=ui)
    _validate_seal(seal, payload, rows[-1], rendered)
    return seal


def _validate_seal(seal, payload, row, rendered):
    from .neurobro_reply import analysis_prompt_bound, archived_analysis_prompt
    _need(type(seal) is dict and set(seal) == {'kind', 'operation', 'request_sha256', 'room',
          'observed_at', 'row_identities', 'rendered_prompt_sha256', 'terminal_ui'}
          and seal['kind'] == KIND and seal['operation'] == payload['operation']
          and seal['request_sha256'] == payload['request_sha256']
          and seal['rendered_prompt_sha256'] == _text_sha(rendered)
          and (analysis_prompt_bound(payload, rendered) or
               (payload == _old_payload(seal) and archived_analysis_prompt(rendered, operation=payload['operation'])))
          and type(seal['observed_at']) in (int, float) and math.isfinite(seal['observed_at'])
          and seal['observed_at'] > 0 and type(seal['row_identities']) is list
          and seal['row_identities'] and all(re.fullmatch('[a-f0-9]{64}', item) for item in seal['row_identities'])
          and row.get('role') == 'user' and row.get('text') == rendered
          and _user_identity(row) == seal['row_identities'][-1])
    ui = seal['terminal_ui']
    if ui == dict(kind=TERMINAL_UI, prompt_sha256=_text_sha(rendered)):
        return
    readback_at, first_idle_at = ui.get('readback_at'), ui.get('first_idle_at')
    _need(all(type(value) in (int, float) and math.isfinite(value) for value in (readback_at, first_idle_at))
          and 0 < readback_at <= first_idle_at <= seal['observed_at'] - IDLE_RECHECK_SECONDS
          and ui == dict(kind=IDLE_UI, prompt_sha256=_text_sha(rendered),
                         readback_at=readback_at, first_idle_at=first_idle_at))


def validate_posted_terminal(proof, payload):
    """Validate the worker projection of the bound terminal capture."""
    seal = proof['analysis_posted_terminal']
    rows = proof['rows']
    rendered = proof['rendered_prompt_receipt']['rendered_prompt']
    _need(len(rows) == 1 and seal['room'] == _room(proof['room'])
          and seal['observed_at'] == proof['observed_at']
          and proof['row_offset'] == len(seal['row_identities']) - 1)
    _validate_seal(seal, payload, rows[0], rendered)
    return seal


def _name(room, anchors):
    from .native_received_analysis import native_digest

    return 'terminal-analysis-' + native_digest(dict(room=room, anchors=anchors)) + '.json'


def _read_json(root, name):
    from .native_chart_followup import _directory, _private_file, pairs

    folder = _directory(root)
    try:
        try:
            raw = _private_file(folder, name, 128 * 1024)
        except FileNotFoundError:
            return None
    finally:
        os.close(folder)
    return json.loads(raw, object_pairs_hook=pairs)


def _read(root, room, anchors):
    value = _read_json(root, _name(room, anchors))
    if value is None:
        return None
    _need(value.get('room') == room and value.get('row_identities') == anchors)
    return value


def _readback_source(capture):
    from .native_daily_room import identities

    return dict(operation=capture['operation'], request_sha256=capture['request_sha256'],
                room=_room(capture['room']), row_identities=identities(capture['rows']))


def _readback_clock(root, capture, prefix, *, retain=False):
    from .native_received_analysis import native_digest
    from .native_turn_batch import _write

    source = _readback_source(capture)
    name = prefix + native_digest(source) + '.json'
    if retain:
        _write(root, name, dict(source=source, observed_at=capture['observed_at']))
    saved = _read_json(root, name)
    if saved is None:
        return None
    when = saved.get('observed_at')
    _need(saved == dict(source=source, observed_at=when) and type(when) in (int, float)
          and 0 < when <= capture['observed_at'])
    return when


def readback_observed(root, capture, *, retain=False):
    return _readback_clock(root, capture, 'posted-analysis-readback-', retain=retain)


def confirm_idle(root, capture, ui):
    readback_at = readback_observed(root, capture)
    if readback_at is None:
        return None
    first_idle_at = _readback_clock(root, capture, 'posted-analysis-idle-', retain=True)
    if readback_at <= first_idle_at <= capture['observed_at'] - IDLE_RECHECK_SECONDS:
        return dict(ui, readback_at=readback_at, first_idle_at=first_idle_at)
    return None


def retain_terminal(root, seal):
    from .native_turn_batch import _write

    room, anchors = seal['room'], seal['row_identities']
    _write(root, _name(room, anchors), seal)
    prior = _read(root, room, anchors)
    _need(prior is not None and prior == dict(seal, observed_at=prior['observed_at'])
          and 0 < prior['observed_at'] <= seal['observed_at'])


def _old_payload(seal):
    operation = seal['operation']
    return dict(operation=operation, request_sha256=seal['request_sha256'],
                marker='HARUN_' + _text_sha(operation)[:32])


def _analysis_cycle(operation):
    match = re.fullmatch(r'(\d{4}-\d{2}-\d{2}:robot-v9:(?:0|[1-9]\d{0,11})):analysis-v9:[A-Z0-9]{1,18}USDT', operation)
    return match[1] if match else None


def terminal_tail_for_successor(room, rows, payload):
    """Reuse the room only for a different request admitted by the worker."""
    from .native_daily_room import identities

    identity = dict(day=room.day, room_id=room.room_id, url=room.bridge.page.url)
    seal = _read(room.store.root, identity, identities(rows))
    if seal is None:
        return False
    old = _old_payload(seal)
    cycle = _analysis_cycle(old['operation'])
    successor = payload['operation']
    _need(cycle is not None and cycle[:10] == room.day and old['operation'] != successor
          and old['request_sha256'] != payload['request_sha256']
          and (_analysis_cycle(successor) == cycle or re.fullmatch(
              re.escape(cycle) + r':screening:[1-9]\d{0,11}:[12]', successor) is not None))
    _validate_seal(seal, old, rows[-1], rows[-1]['text'])
    current = read_terminal_ui(room.bridge, room.native, rows[-1]['text'], allow_idle=True)
    return (current is not None and current['kind'] in (TERMINAL_UI, IDLE_UI)
            and current['prompt_sha256'] == seal['rendered_prompt_sha256'])


def terminal_in_prefix(store, record, rows, anchors):
    """An archived user-only terminal tail may make later prefixes odd."""
    from .native_daily_room import identities

    actual = identities(rows)
    for offset in range(min(len(anchors), len(rows)) - 1, -1, -1):
        if rows[offset].get('role') != 'user':
            continue
        seal = _read(store.root, _room(record), actual[:offset + 1])
        if seal is not None:
            old = _old_payload(seal)
            _need(_analysis_cycle(old['operation']) is not None and old['operation'][:10] == record['day'])
            _validate_seal(seal, old, rows[offset], rows[offset]['text'])
            return True
    return False
