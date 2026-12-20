"""Delegate clarification inside the existing native browser transaction.

The native actor, browser profile, first prompt, ROBOT dispatch gate, chart
capture, response identifier, receipt callback and worker/gateway remain the
execution authority. This wrapper never starts Chromium or a coordinator.
"""
from __future__ import annotations

import copy
import hashlib
import importlib
import json
import logging
import math
import os
import re
import time
from datetime import datetime, timezone

from .native_file_upload import NativeDataFileDelivery, enabled as data_file_mode
from .native_data_files import chart_only_question, final_json_prompt
from .neurobro_reply import (ReplyIncomplete, parse_reply_for_payload, parse_reviewed_analysis,
                            screening_interpretation, author_market_hold, screening_excluded_followup,
                            screening_clarification_question, confirmed_readable_market_hold,
                            generic_attachment_question)
from .llm import web_prompt_allowed


logger = logging.getLogger(__name__)


# A technical budget for one native browser RPC, not a discussion-round or
# trading limit. Each model call and each material Send keeps its own checks.
OWNER_DIALOGUE_TIMEOUT_SECONDS = 900

# Request only after an observed author reply needs its final setup clarified.
# No price examples: executable values must be supplied by Neurobro itself.
_SNAPSHOT_UTC_CLARIFICATION = (
    'Sebutkan timestamp UTC dan candle tertutup terakhir yang terlihat pada '
    'masing-masing chart, serta bagian yang belum tervalidasi.')

FINAL_SETUP_JSON_REQUEST = (
    'Jika keputusanmu sudah final, balas JSON singkat: COIN, ARAH, ENTRY, TP, SL. '
    'ARAH LONG/SHORT/HOLD; untuk HOLD harga null.')


_ENTRY_SL_REVIEW = (
    'Mohon pertegas keputusan saat ini untuk coin yang sedang dibahas. '
    'Untuk setup aktif, jelaskan ENTRY dan SL di luar sapuan wick berdasarkan invalidasi struktur.')
_TARGET_QUESTION = re.compile(
    r'\b(?:tp\d*|take[\s_-]*profit|target(?:\s+(?:profit|harga))?|r\s*[:/]?\s*r|'
    r'risk[\s/_-]*reward|reward[\s/_-]*risk|rasio\s+(?:imbalan|risiko)|\d+\s*r)\b'
    r'|\b1\s*:\s*\d+\b', re.I)


def _entry_sl_question(question):
    # Replayed drafts remain immutable. A target-only clarification cannot
    # authorize a setup or impose a ratio on the analyst.
    return _ENTRY_SL_REVIEW if _TARGET_QUESTION.search(question) else question


def _open_analysis_question(draft, answer, error, complete):
    """Use an open question about the author's actual unresolved point.

    Never convert a questionable CLARIFY into approval. A draft featuring
    choices or a new trigger is not evidence that such a trigger exists.
    """
    if error == 'NEUROBRO_INPUT_UNREADABLE':
        return 'Gunakan hanya chart 1H dan 15M. Bagian mana yang belum bisa kamu baca pada chart tersebut?'
    topic = (r'\b(?:retest|breakout|reclaim|rejection|penolakan|konfirmasi|penutupan|candle|volume|wick|sapuan|'
             r'swing high|swing low|divergensi|RSI|EMA|VWAP|ATR|15M|1H)\b')
    # A context-first draft may fail the open-question grammar even when
    # Mini identified one concrete gap. Rephrase only a shared observation,
    # never send a new trigger, a menu of answers or a price suggestion.
    if (complete and error is None and draft.count('?') == 1
            and not re.search(r'\b(?:atau|hold|pilih|harus|wajib|pastikan|konfirmasikan)\b', draft, re.I)
            and not _TARGET_QUESTION.search(draft)
            and (not re.match(r'^(?:apa|bagaimana|mengapa|berapa|di mana|mana|kapan|seperti apa)\b', draft, re.I)
                 or re.search(r'\bsyarat\b', draft, re.I) and not re.search(r'\bsyarat\b', answer, re.I))):
        focus = {m.group().casefold() for m in re.finditer(r'\b(?:entry|sl|stop loss)\b', draft, re.I)}
        shared = {m.group().casefold() for m in re.finditer(topic, draft, re.I)}
        anchors = shared - {'15m', '1h', 'candle', 'konfirmasi'}
        if (len(focus) == len(anchors) == 1 and all(
                re.search(r'\b' + re.escape(term) + r'\b', answer, re.I) for term in focus | shared)):
            anchor = next(iter(anchors))
            subject = next(iter(focus)).upper()
            return f'Bagaimana kaitan {anchor} yang kamu sebutkan dengan {subject} pada setup ini?'
    if (re.fullmatch(r'(?:apa|bagaimana|mengapa|berapa|di mana|mana|kapan|seperti apa)\b[^?!\n\r]+\?', draft, re.I)
            and not re.search(r'\b(?:atau|apakah|hold|long|short|pilih|sebaiknya|harus|wajib|pastikan|konfirmasikan)\b',
                              draft, re.I)
            and not _TARGET_QUESTION.search(draft)
            and all(word.casefold() in answer.casefold() for word in re.findall(topic, draft, re.I))
            and (error != 'NEUROBRO_SETUP_CONDITIONAL' or re.search(topic, draft, re.I))):
        return draft
    if error == 'NEUROBRO_SETUP_CONDITIONAL':
        trigger = re.search(r'\b(?:rejection|penolakan|reclaim|breakout|penutupan candle|retest|candle)\b', answer, re.I)
        detail = ' terkait ' + trigger.group() if trigger else ''
        return f'Bagaimana status syarat konfirmasi ENTRY{detail} yang kamu sebutkan?'
    if complete:
        # An invalid request to reopen a complete answer may not become a
        # new Send or authorize a directional setup without Mini approval.
        raise ReplyIncomplete('NEUROBRO_CLARIFICATION_NO_PROGRESS')
    if re.search(r'\b(?:sl|stop loss|invalidasi)\b', answer, re.I):
        return 'Bagaimana letak invalidasi pada struktur yang kamu jelaskan?'
    return 'Bagaimana keputusan akhir untuk analisis yang kamu jelaskan tadi?'


def _same_text(left, right):
    return (type(left) is str and type(right) is str
            and left.replace('\r\n', '\n').strip() == right.replace('\r\n', '\n').strip())


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
        ensure_ascii=True, allow_nan=False).encode('ascii')


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _require_web_prompt(text):
    if not web_prompt_allowed(text):
        raise ValueError('NATIVE_WEB_PROMPT_POLICY_REFUSED')
    return text


def _render_web_prompt(native, payload):
    formatter = getattr(native, 'user_prompt', None)
    rendered = _require_web_prompt(formatter(payload) if callable(formatter) else payload.get('prompt'))
    # Historical cached drafts stay readable but must not authorize a new
    # chart upload under their old file contract.
    if data_file_mode(native, payload) and chart_only_question(rendered) != rendered:
        raise ValueError('NATIVE_WEB_PROMPT_POLICY_REFUSED')
    return rendered


def _compose_question(client, request):
    """Resolve a definitely refused analysis draft without asking Mini again."""
    from .dialogue_service import DialogueError, validate_result, validate_web_question
    from .native_prompt_composition import outbound_question

    analysis = request['phase'] == 'COMPOSE_ANALYSIS'
    try:
        result = validate_result(client.compose(request), request)
    except DialogueError as error:
        if not analysis or str(error) != 'DIALOGUE_PRICE_PROPOSAL_REFUSED':
            raise
        refusal = 'DIALOGUE_PRICE_PROPOSAL_REFUSED'
    else:
        if result['decision']['action'] != 'PROMPT':
            raise ValueError('NATIVE_COMPOSE_RESULT_UNVERIFIED')
        question = result['decision']['question']
        if not analysis:
            return question, None
        try:
            return outbound_question(question), None
        except ValueError as error:
            if str(error) != 'NATIVE_COMPOSE_RENDER_UNVERIFIED':
                raise
            refusal = 'NATIVE_COMPOSE_RENDER_UNVERIFIED'

    # The native operation already carries the owner's source prompt. Check
    # it separately, and never forward text from the refused Mini decision.
    question = validate_web_question(request['reply'], request)
    if question != request['reply']:
        raise ValueError('NATIVE_SOURCE_PROMPT_UNVERIFIED')
    return question, refusal


def _store_new_composed_prompt(cache, payload, question, model_request_id):
    """Archive the phase footer only on a genuinely new composed render.

    The shallow view shares the existing atomic store, not mutable formatter
    state. A stored historical render wins unchanged, even after restart. The
    canonical native renderer stays untouched for old native receipt recovery.
    Production installs this cache for every phase via archive_root/DailyRoom;
    unconfigured cacheless probes retain their separate legacy protocol.
    """
    from .native_prompt_composition import compact_protocol
    view = copy.copy(cache)
    original = cache.original
    def render(projected):
        return final_json_prompt(payload, compact_protocol(original(projected), payload))
    view.original = render
    if (payload.get('output_schema', {}).get('required') == ['symbol', 'order_ref', 'decision']
            and chart_only_question(question) != question):
        from .native_prompt_composition import outbound_question
        question = chart_only_question(outbound_question(question))
    return view.store(payload, question, model_request_id)


def _source_facts(payload):
    from .dialogue_service import FACT_KEYS, validate_source_facts
    context = payload.get('context') or {}
    result = []
    for name, producer in (('risk_manager_facts', 'RISK_MANAGER'),
            ('pending_order_context', 'OWNED_PENDING_ORDER')):
        values = context.get(name)
        if isinstance(values, dict):
            copied = {key: copy.deepcopy(value) for key, value in values.items() if key in FACT_KEYS}
            result.append({'producer': producer, 'operation': payload['operation'],
                'values': copied, 'sha256': _digest(copied)})
    return validate_source_facts(result)


def _phase(payload, required):
    from .native_pending_protocol import dialogue_phase_for_payload
    return dialogue_phase_for_payload(payload, required)


class NativeTPConfirmationUnavailable(ValueError):
    pass


def _neurobro_tp_confirmation(output, context, *, now):
    """Compatibility shim: execution TP is now the owner's Risk Manager policy.

    Neurobro's original recommendation stays intact. Normalizing only execution
    TP must not create another chat round or ask Neurobro to revise ENTRY/SL.
    """
    return None


class DelegatedDOMBridge:
    """Use native DOM completion/provenance code for the actual final answer."""
    def __init__(self, bridge, client, *, native=None, converter=None,
                 monotonic=time.monotonic, wall_clock=time.time,
                 fresh_charts=None, followup_receipt=None, daily_room=None,
                 native_turn_batch=None, compose_enabled=False):
        self.daily_room = daily_room
        self.native_turn_batch = native_turn_batch
        self.native = native or importlib.import_module(type(bridge).__module__)
        self.bridge, self.client = bridge, client
        self._office_dialogue = None
        from .native_evaluation_protocol import install_dom_protocol
        if callable(getattr(self.native, 'request_kind', None)):
            install_dom_protocol(vars(self.native))
        self.clock, self.wall_clock = monotonic, wall_clock
        if converter is None:
            from .native_market_context import convert_native_market_context
            converter = convert_native_market_context
        self.converter = converter
        self.prompt_cache = None
        if compose_enabled:
            if daily_room is None or not callable(getattr(native or self.native, "user_prompt", None)):
                raise ValueError("NATIVE_COMPOSE_CONFIGURATION_UNVERIFIED")
            from .native_prompt_composition import PromptCompositionCache
            self.prompt_cache = PromptCompositionCache(self.native, daily_room.store.root)
        # The authenticated native actor supplies these two application-scoped
        # operations. This DOM hook cannot fetch data, launch a browser or pick
        # an archive path. The existing operation deadline remains authoritative.
        if (fresh_charts is not None and not callable(fresh_charts)
                or followup_receipt is not None and not callable(followup_receipt)):
            raise ValueError('NATIVE_FOLLOWUP_CONFIGURATION_UNVERIFIED')
        self.fresh_charts, self.followup_receipt = fresh_charts, followup_receipt
        for name in ('ask', '_answer', '_turns', '_visible', 'status'):
            if not callable(getattr(bridge, name, None)):
                raise ValueError('NATIVE_BROWSER_HOOK_UNVERIFIED')
        for name in ('image_artifacts', 'exact_json', 'OutcomeUnknown'):
            if not callable(getattr(self.native, name, None)):
                raise ValueError('NATIVE_BROWSER_HOOK_UNVERIFIED')

    def __getattr__(self, name):
        return getattr(self.bridge, name)

    def ask(self, payload, dispatch_check, *, chart_images=(), chart_evidence=(),
            deadline=None, receipt_callback=None):
        if self.native_turn_batch is not None:
            self.native_turn_batch.begin(payload)
        if self.daily_room is not None:
            with self.daily_room.operation(payload):
                return self._ask(payload, dispatch_check, chart_images=chart_images,
                    chart_evidence=chart_evidence, deadline=deadline,
                    receipt_callback=receipt_callback)
        return self._ask(payload, dispatch_check, chart_images=chart_images,
            chart_evidence=chart_evidence, deadline=deadline,
            receipt_callback=receipt_callback)

    def _ask(self, payload, dispatch_check, *, chart_images=(), chart_evidence=(),
            deadline=None, receipt_callback=None, _received=None):
        # Explicit native probe/evidence callbacks retain their existing path.
        # Normal BrowserActor._research has no callback and owns this transaction.
        if receipt_callback is not None:
            _render_web_prompt(self.native, payload)  # Before native upload/Send.
            delivery = None
            if data_file_mode(self.native, payload):
                def callback_gate():
                    # Native OFF probe dispatch_check is a one-use consume,
                    # not a repeatable predicate. DOM.ask owns its sole call
                    # immediately before Send, as with the native PNG path.
                    if (self.bridge.status() != 'CONNECTED'
                            or deadline is not None and (type(deadline) not in (int, float)
                                or not math.isfinite(deadline) or self.clock() >= deadline)):
                        raise self.native.OutcomeUnknown()
                delivery = NativeDataFileDelivery(self.bridge, self.native, callback_gate,
                    wall_clock=self.wall_clock).install()
            try:
                return self.bridge.ask(payload, dispatch_check, chart_images=chart_images,
                    chart_evidence=chart_evidence, deadline=deadline,
                    receipt_callback=(delivery.receipt_callback(receipt_callback)
                        if delivery is not None else receipt_callback))
            finally:
                if delivery is not None:
                    delivery.close()
        if not callable(dispatch_check):
            raise ValueError('NATIVE_DISPATCH_CALLBACK_UNVERIFIED')
        started = self.clock()
        timeout = self.bridge.timeout
        if (type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0
                or type(deadline) not in (int, float) or not math.isfinite(deadline)
                or deadline <= started):
            raise ValueError('NATIVE_OPERATION_DEADLINE_UNVERIFIED')
        # A conservative subset of the native deadline; never extend its budget.
        until = min(deadline, started + timeout)
        original_answer = self.bridge._answer
        original_exact_json = self.native.exact_json
        state = {'phase': 'INITIAL', 'previous': None, 'stable': 0, 'prefix': None,
                 'question': None, 'url': None, 'reviewed': False,
                 'fresh': None, 'fresh_names': [], 'bound_charts': None,
                 'followup_intents': [], 'initial_url': None, 'turn_names': [],
                 'accepted_reply_sha256': None, 'accepted_output': None,
                 'asked_questions': [], 'screening_interpretation': None}
        if _received is not None:
            # Only the actor's received-turn adapter supplies this private seed.
            # It has just observed the same BOUND room and every posted intent;
            # it does not grant dispatch or manufacture a completion.
            rows = copy.deepcopy(_received['rows'])
            names = copy.deepcopy(_received['turn_names'])
            if (receipt_callback is not None or not rows or len(rows) != 2 * len(names)
                    or rows[-1].get('complete') is not True
                    or rows[0]['text'] != _received['prompt']):
                raise ValueError('NATIVE_RECEIVED_SEED_UNVERIFIED')
            state.update(phase='RECEIVED', prompt=_received['prompt'],
                attachments=names[0], turn_names=names,
                prefix=rows[:-2] if len(rows)>2 else None,
                question=rows[-2]['text'], url=self.bridge.page.url,
                initial_url=self.bridge.page.url,
                followup_intents=copy.deepcopy(_received['followup_intents']),
                bound_charts=copy.deepcopy(_received['bound_charts']))
        payload_digest = _digest(payload)
        from .native_data_files import _owner_top50
        review_top50 = _owner_top50(payload)
        from .neurobro_reply import advisory_analysis, entry_sl_analysis
        entry_sl = entry_sl_analysis(payload)
        advisory = advisory_analysis(payload)
        from .native_evaluation_protocol import is_evaluation_schema
        historical = is_evaluation_schema(payload.get('output_schema'))
        evaluation = None
        if historical:
            from .native_evaluation_browser import HistoricalEvaluation
            evaluation = HistoricalEvaluation(self, payload, until)
        file_mode = data_file_mode(self.native, payload)
        delivery = None
        context = payload.get('context')
        office_symbol = context.get('symbol') if type(context) is dict else None

        def display(phase):
            # Replace a single immutable observation for the actor's status
            # reader. Never put it into native transaction state or receipts.
            self._office_dialogue = (phase, office_symbol)

        def unknown():
            raise self.native.OutcomeUnknown()

        def gate(*, check_material=False):
            # Retain the failing predicate's actual observation. Evaluating the
            # gate again after an UNKNOWN journal transition cannot explain why
            # the original in-flight read stopped. Keep native short-circuit
            # order and exactly one call to each reached predicate.
            current = self.clock()
            status = permission = current_url = None
            def failed(reason):
                state['gate_failure'] = {'reason': reason, 'clock': current,
                    'deadline': until, 'phase': state['phase'], 'check_material': check_material,
                    'site_status': status if isinstance(status, str) and re.fullmatch(
                        '[A-Z][A-Z_]{0,39}', status) else None,
                    'dispatch': None if permission is None else permission is True,
                    'initial_url_sha256': (hashlib.sha256(state['initial_url'].encode()).hexdigest()
                        if isinstance(state['initial_url'], str) else None),
                    'current_url_sha256': (hashlib.sha256(current_url.encode()).hexdigest()
                        if isinstance(current_url, str) else None)}
                unknown()
            if current >= until:
                failed('DEADLINE')
            status = self.bridge.status()
            if status != 'CONNECTED':
                failed('SITE_STATUS')
            permission = dispatch_check()
            if permission is not True:
                failed('DISPATCH_NOT_PERMITTED')
            if state['initial_url'] is not None:
                current_url = self.bridge.page.url
                if current_url != state['initial_url']:
                    failed('CONVERSATION_URL_CHANGED')
            if _received is not None and _received.get('manual_contexts'):
                from .native_received_continuation import filter_manual_operation_rows
                previous_names=self.bridge.uploaded_names
                try:
                    self.bridge.uploaded_names=[]
                    filter_manual_operation_rows(self.bridge._turns(),_received['manual_contexts'])
                finally:self.bridge.uploaded_names=previous_names
            if check_material:
                # Reuse the native PNG, timeframe, symbol, hash and age admission.
                if state['fresh'] is not None:
                    fresh = state['fresh']
                    self.native.image_artifacts(fresh['chart_images'], fresh['chart_evidence'])
                    # The immutable original request remains in the journal. It is
                    # not the current chart after a verified refresh has replaced
                    # the discussion material; do not expire that fresh material
                    # merely because the original chart is now old.
                    self.converter(fresh['context'], now=self.wall_clock())
                else:
                    self.native.image_artifacts(chart_images, chart_evidence)
                if (self.prompt_cache is not None and payload.get('context') is not None and not historical
                        and _phase(payload, payload.get('output_schema', {}).get('required'))
                            in ('ANALYSIS', 'PENDING_REVIEW')):
                    from .native_chart_followup import material_dispatch_provenance
                    active = state['fresh']
                    context = active['context'] if active is not None else payload['context']
                    evidence = active['chart_evidence'] if active is not None else chart_evidence
                    # New composed workflow requires website screenshots. The old
                    # renderer remains admitted only on its unchanged legacy path.
                    state['material_send_check'] = material_dispatch_provenance(
                        context, evidence, now=self.wall_clock())
            if _digest(payload) != payload_digest:
                unknown()

        def turns_with_names(names):
            previous_names = self.bridge.uploaded_names
            try:
                self.bridge.uploaded_names = list(names)
                rows=self.bridge._turns()
                if _received is not None and _received.get('manual_contexts'):
                    from .native_received_continuation import filter_manual_operation_rows
                    rows=filter_manual_operation_rows(rows,_received['manual_contexts'],attachment_projection=True)
                return rows
            finally:
                self.bridge.uploaded_names = previous_names

        def transcript(*, allow_pending=False):
            # Native attachment verification accepts names for one upload at a
            # time. Reconstruct each owned user turn with its own exact names;
            # never let the latest upload invalidate or disguise earlier turns.
            retries = 0
            while True:
                rows = turns_with_names([])
                prefix = state['prefix']
                if prefix is not None:
                    # A transient attachment projection cannot hide a changed
                    # message, role, completion flag or native message ID.
                    if len(rows) < len(prefix) or any(
                            {key: value for key, value in row.items() if key != 'attachments'}
                            != {key: value for key, value in expected.items() if key != 'attachments'}
                            for row, expected in zip(rows, prefix)):
                        unknown()
                pending_offset = len(prefix) if allow_pending and prefix is not None else None
                unfinished = pending_offset is not None and (len(rows) < pending_offset + 2
                    or rows[pending_offset+1].get('complete') is not True)
                missing = None
                for index, names in enumerate(state['turn_names']):
                    offset = index * 2
                    # The just-sent user turn/images and streaming answer can
                    # appear incrementally. The completed prefix stays strict.
                    if unfinished and offset == pending_offset:
                        continue
                    projected = turns_with_names(names)
                    if len(projected) != len(rows) and not (unfinished
                            and pending_offset <= len(projected) <= pending_offset + 2
                            and pending_offset <= len(rows) <= pending_offset + 2):
                        unknown()
                    if offset >= len(rows):
                        continue
                    for other in range(1, len(rows), 2):
                        if unfinished and other == pending_offset + 1:
                            continue
                        if projected[other] != rows[other]:
                            unknown()
                    row = projected[offset]
                    if prefix is not None and offset < len(prefix) and (
                            {key: value for key, value in row.items() if key != 'attachments'}
                            != {key: value for key, value in prefix[offset].items() if key != 'attachments'}):
                        unknown()
                    attachments = row.get('attachments', [])
                    if type(attachments) is not list:
                        unknown()
                    if sorted(attachments) != sorted(names):
                        # React can briefly remove an existing file tile while
                        # the next answer appears. Missing witnesses are pending,
                        # never accepted or replaced with cached attachments.
                        if not names or attachments not in ([], ['UNCONFIRMED']):
                            unknown()
                        missing = {'scope': 'PENDING_ATTACHMENT_READ_NOT_DELIVERY_PROOF',
                            'offset': offset, 'expected_names': list(names),
                            'observed_names': list(attachments), 'resamples': retries,
                            'prefix_message_fields_verified': prefix is not None}
                        self.bridge.native_attachment_projection = missing
                        if delivery is not None and delivery.observations:
                            delivery.observations[-1]['turn_projection'] = missing
                        break
                    rows[offset] = row
                if missing is None:
                    if retries:
                        gate()
                        self.bridge.native_attachment_projection.update(recovered=True, resamples=retries)
                    return rows
                gate()  # Current dispatch, URL and original deadline still own this read.
                retries += 1
                self.bridge.page.wait_for_timeout(25)

        def prepare_fresh_followup(question, market, prefix):
            # Question-only analysis is no longer admitted. A pre-200 release
            # with no actor callbacks fails closed before filling or sending a
            # second message; ordinary screening still needs no symbol chart.
            _require_web_prompt(question)  # Before collecting/uploading another material turn.
            if (not callable(self.fresh_charts) or not callable(self.followup_receipt)
                    or not callable(getattr(self.native, 'user_prompt', None))
                    or not callable(getattr(self.bridge, '_upload', None))):
                unknown()
            gate()
            refresh_started = self.wall_clock()
            fresh = self.fresh_charts(payload=copy.deepcopy(payload), deadline=until,
                dispatch_check=dispatch_check)
            gate()
            if (type(fresh) is not dict
                    or set(fresh) != {'context', 'chart_images', 'chart_evidence'}
                    or type(fresh['context']) is not dict
                    or type(fresh['chart_images']) not in (list, tuple)
                    or type(fresh['chart_evidence']) not in (list, tuple)
                    or len(fresh['chart_images']) != 2 or len(fresh['chart_evidence']) != 2
                    or any(type(path) is not str or not path for path in fresh['chart_images'])):
                unknown()
            fresh = copy.deepcopy(fresh)
            current = self.wall_clock()
            projected = self.converter(fresh['context'], now=current)
            from .llm import validated_market_context
            validated_market_context(projected, now=current)
            if (projected['symbol'] != market['symbol']
                    or projected['observed_at'] < refresh_started
                    or projected['observed_at'] < market['observed_at']
                    or projected['server_time_ms'] < market['server_time_ms']
                    or not 0 <= current-projected['observed_at']):
                unknown()
            fields = {'source', 'symbol', 'timeframe', 'captured_at', 'sha256', 'bytes'}
            from .native_chart_capture import SOURCE
            expected_source = getattr(self.fresh_charts, 'expected_source', None)
            if type(expected_source) is not str:
                expected_source = SOURCE
            frames = set()
            for row in fresh['chart_evidence']:
                if (type(row) is not dict or set(row) != fields
                        or row['source'] != expected_source or row['symbol'] != market['symbol']
                        or row['timeframe'] not in ('15m', '1h') or row['timeframe'] in frames):
                    unknown()
                captured = datetime.fromisoformat(row['captured_at'].replace('Z', '+00:00'))
                if (captured.tzinfo is None or captured.utcoffset() != timezone.utc.utcoffset(captured)
                        or not projected['observed_at'] <= captured.timestamp() <= current
                        or int(current*1000)//(900000 if row['timeframe']=='15m' else 3600000)
                            != int(captured.timestamp()*1000)//(900000 if row['timeframe']=='15m' else 3600000)):
                    unknown()
                frames.add(row['timeframe'])
            artifacts = self.native.image_artifacts(fresh['chart_images'], fresh['chart_evidence'])
            if type(artifacts) is not list or len(artifacts) != 2:
                unknown()
            followup_payload = copy.deepcopy(payload)
            followup_payload['context'], followup_payload['prompt'] = fresh['context'], question
            rendered = self.native.user_prompt(followup_payload)
            rendered = (final_json_prompt(followup_payload, rendered, entry_sl_followup=True, advisory_followup=advisory)
                if entry_sl else final_json_prompt(followup_payload, rendered))
            _require_web_prompt(rendered)
            if (type(rendered) is not str or not rendered.startswith(question)
                    or len(rendered.encode()) > 384*1024
                    or (not file_mode and json.dumps(projected, sort_keys=True, separators=(',', ':'),
                        ensure_ascii=False, allow_nan=False) not in rendered)):
                unknown()
            from .native_analysis_receipt import question_was_answered
            if question_was_answered(payload,prefix,context=fresh['context'],
                    rendered_question=rendered,intents=state['followup_intents']):
                raise ReplyIncomplete('NEUROBRO_CLARIFICATION_NO_PROGRESS')
            composers = self.bridge._visible(self.bridge._dom_contract.composer)
            if len(composers) != 1 or composers[0].input_value():
                unknown()
            gate()  # A PNG upload is an external browser action as well.
            if _received is not None:
                _received['before_upload']()
            bound = self.bridge._upload(composers[0], followup_payload, artifacts)
            names = list(self.bridge.uploaded_names)
            if (type(bound) is not list or len(bound) != 2 or len(names) != 2
                    or any(type(name) is not str or not name or len(name) > 240 for name in names)
                    or len(set(names)) != 2
                    or transcript() != prefix):
                unknown()
            identifiers = set()
            for row, witness in zip(bound, fresh['chart_evidence']):
                if (type(row) is not dict or set(row) != fields | {'attachment_id'}
                        or {key: row[key] for key in fields} != witness
                        or type(row['attachment_id']) is not str
                        or re.fullmatch(r'[A-Za-z0-9_.:-]{1,160}', row['attachment_id']) is None
                        or row['attachment_id'] in identifiers):
                    unknown()
                identifiers.add(row['attachment_id'])
            intent = {'schema_version': 1, 'kind': 'NATIVE_200_CHART_FOLLOWUP',
                'operation': payload['operation'], 'request_sha256': payload['request_sha256'],
                'marker': payload['marker'], 'original_payload_sha256': payload_digest,
                'initial_context_sha256': _digest(payload['context']),
                'followup_context_sha256': _digest(fresh['context']),
                'projected_context_sha256': _digest(projected),
                'initial_prompt_sha256': hashlib.sha256(state['prompt'].encode()).hexdigest(),
                'followup_prompt_sha256': hashlib.sha256(rendered.encode()).hexdigest(),
                'initial_reply_sha256': hashlib.sha256(state['previous'].encode()).hexdigest(),
                'initial_turns_sha256': _digest(prefix),
                'conversation_url_sha256': hashlib.sha256(state['initial_url'].encode()).hexdigest(),
                'initial_chart_evidence': copy.deepcopy(list(chart_evidence)),
                'initial_attachment_names': list(state['attachments']),
                'followup_chart_evidence': copy.deepcopy(bound), 'followup_attachment_names': names,
                'observed_at': projected['observed_at'], 'closed_candles_per_timeframe': 200,
                'closed_candles_total': 400}
            if _received is not None and _received.get('manual_contexts'):
                intent['manual_context_receipts']=[{k:item['receipt'][k]for k in('name','sha256','bytes')}
                    for item in _received['manual_contexts']]
            intent.update(followup_sequence=len(state['followup_intents']) + 1,
                previous_followup_intent_sha256=(
                    _digest(state['followup_intents'][-1]) if state['followup_intents'] else None))
            state.update(fresh=fresh, fresh_names=names, bound_charts=copy.deepcopy(bound))
            gate(check_material=True)
            if self.prompt_cache is not None and state.get('material_send_check') is not None:
                intent['material_send_check'] = copy.deepcopy(state['material_send_check'])
            # The actor must create this intent exclusively and durably before
            # any followup click. An existing/unknown intent cannot be replayed.
            if self.followup_receipt(stage='INTENT', receipt=copy.deepcopy(intent),
                    deadline=until) is not True:
                unknown()
            state['followup_intents'].append(intent)
            gate()
            return rendered

        def send_followup(question, market, observed_turns, answer, phase):
            if _received is not None and _received.get('review_only')is True:
                raise ValueError('SCREENING_RECOVERY_RECEIVED_REPLY_INCOMPLETE')
            display('COMPOSE')
            if phase == 'SCREENING':
                question = final_json_prompt(payload, question)
            _require_web_prompt(question)
            prefix = copy.deepcopy(observed_turns)
            if (len(prefix) != 2 * len(state['turn_names'])
                    or prefix[-1].get('text') != answer
                    or prefix[0].get('role') == prefix[1].get('role')
                    or prefix[-1].get('complete') is not True):
                unknown()
            # The operation remains bound by native transcript/receipts. Human
            # discussion needs no repeated JSON schema or marker code block.
            if phase in ('ANALYSIS', 'PENDING_REVIEW'):
                question = prepare_fresh_followup(question, market, prefix)
            if evaluation is not None:
                composers = self.bridge._visible(self.bridge._dom_contract.composer)
                if len(composers) != 1 or composers[0].input_value(): unknown()
                question,names,_ = evaluation.prepare_followup(question,composers[0],delivery,payload)
                state['fresh_names'] = names
            _require_web_prompt(question)
            composers = self.bridge._visible(self.bridge._dom_contract.composer)
            if len(composers) != 1 or composers[0].input_value():
                unknown()
            composer = composers[0]
            gate()
            display('SEND')
            composer.fill(question, timeout=self.bridge._timeout(5000))
            if (not _same_text(composer.input_value(), question)
                    or transcript() != prefix):
                unknown()
            buttons = self.bridge._visible(self.bridge._dom_contract.send)
            if len(buttons) != 1 or not buttons[0].is_enabled():
                unknown()
            gate(check_material=True)  # Actual Send boundary owns current material freshness.
            if _received is not None:
                # Durable admission precedes the single irreversible UI click.
                # A crash after this callback is UNKNOWN, never a replay grant.
                _received['before_send']()
                gate(check_material=True)
            state.update(phase='FOLLOWUP_SENT', prefix=prefix, question=question,
                         url=self.bridge.page.url, previous=None, stable=0)
            state['turn_names'].append(list(state['fresh_names']))
            if evaluation is not None:
                evaluation.before_send(question, transcript=prefix)
                gate()
            _require_web_prompt(question)  # Recheck the exact text at the click boundary.
            buttons[0].click(timeout=self.bridge._timeout(5000))
            display('ANALYZE')

        def review(answer):
            display('REVIEW')
            gate()
            observed_turns = transcript()
            if not observed_turns or observed_turns[-1].get('text') != answer:
                unknown()
            required = payload.get('output_schema', {}).get('required')
            if type(required) is not list or any(type(key) is not str for key in required):
                unknown()
            phase = _phase(payload, required)
            # For Top 50 a parsed HOLD is evidence, not permission to skip Mini.
            # Historical non-Top-50 operations retain their previous behavior.
            readable_market_hold = (review_top50 and phase == 'ANALYSIS'
                and confirmed_readable_market_hold(answer, (payload.get('context') or {}).get('symbol')))
            terminal_market_hold = (not review_top50 and phase == 'ANALYSIS'
                and author_market_hold(answer, (payload.get('context') or {}).get('symbol')))
            if terminal_market_hold:
                state.update(phase='ACCEPT', reviewed=True,
                    accepted_reply_sha256=hashlib.sha256(answer.encode()).hexdigest(),
                    accepted_output=parse_reply_for_payload(answer, payload))
                return
            if evaluation is not None:
                # Preserve this ACTUAL per-turn reply before a model/network
                # failure can obscure it; this receipt never authorizes trading.
                evaluation.note_reply(answer,observed_turns)
            active_context = state['fresh']['context'] if state['fresh'] is not None else payload.get('context')
            if review_top50 and _received is not None and state['fresh'] is None and state['followup_intents']:
                # A recovered answer belongs to the latest posted four-file turn,
                # not to the market snapshot from the first message.
                active_context = _received.get('latest_review_context')
                if type(active_context) is not dict or _digest(active_context) != state['followup_intents'][-1]['followup_context_sha256']:
                    unknown()
            stale_review = False
            def refresh_for_setup():
                reference = {'symbol': active_context['symbol'],
                    'observed_at': active_context['fetched_at'], 'server_time_ms': active_context['server_time']}
                send_followup('Aku kirim chart 1H/15M terbaru untuk coin yang sama. '
                    'Perbarui keputusan berdasarkan kondisi terkini.', reference, observed_turns, answer, phase)
            if phase in ('ANALYSIS', 'PENDING_REVIEW'):
                observed = active_context.get('fetched_at') if isinstance(active_context, dict) else None
                received_refresh = (_received is not None and state['fresh'] is None)
                server = active_context.get('server_time') if isinstance(active_context, dict) else None
                series_changed = (type(server) is int and any(
                    int(self.wall_clock()*1000)//interval != server//interval
                    for interval in (900000,3600000)))
                review_received_hold = False
                if (phase == 'ANALYSIS' and received_refresh and not series_changed
                        and not state['followup_intents']):
                    try:
                        review_received_hold = parse_reply_for_payload(answer, payload).get('side') == 'HOLD'
                    except (ReplyIncomplete, KeyError):
                        pass
                # The recovered first turn still has its original current
                # materials. Let Mini resolve a parsed HOLD before requesting
                # fresh charts. Existing conflict and input checks still apply.
                stale_review = review_top50 and (series_changed or received_refresh)
                if not review_top50 and (series_changed or (received_refresh and not review_received_hold)):
                    # The reply is known, not an uncertain Send. Refresh before
                    # accepting a market decision from old charts; timestamps
                    # remain their real production values throughout.
                    reference = {'symbol': active_context.get('symbol'),
                        'observed_at': observed, 'server_time_ms': active_context.get('server_time')}
                    question = ('Aku kirim chart 1H/15M terbaru untuk '+str(active_context.get('symbol'))+'. '
                        'Lanjutkan analisis berdasarkan bahan ini dan pembahasan sebelumnya.'
                        if received_refresh else
                        'Aku kirim chart 1H/15M terbaru untuk coin yang sama. '
                        'Perbarui keputusan berdasarkan kondisi terkini.')
                    if received_refresh and _received.get('manual_contexts'):
                        question+=' '+FINAL_SETUP_JSON_REQUEST
                    send_followup(question,
                        reference, observed_turns, answer, phase)
                    return
            market = None if phase in ('SCREENING', 'POST_TRADE_EVALUATION') else self.converter(
                 active_context, now=active_context['fetched_at'] if review_top50 else self.wall_clock())
            operation = payload.get('operation')
            request_sha = payload.get('request_sha256')
            if type(operation) is not str or type(request_sha) is not str:
                unknown()
            reply_sha = hashlib.sha256(answer.encode()).hexdigest()
            identity = hashlib.sha256(json.dumps({'operation': operation,
                'request_sha256': request_sha, 'reply_sha256': reply_sha,
                'phase': phase, 'transcript_sha256': _digest(observed_turns)},
                sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            request = {'schema_version': 1, 'request_id': identity,
                'conversation_id': (self.daily_room.conversation_id if self.daily_room is not None
                    else operation), 'phase': phase, 'reply': answer,
                'reply_sha256': reply_sha, 'market_context': market,
                'gate': {'robot_on': True, 'native_dispatch_verified': True},
                'deadline_epoch': self.wall_clock() + min(90.0, until - self.clock())}
            if review_top50:
                request['analysis_snapshot'] = True
            if phase in ('SCREENING','ANALYSIS','PENDING_REVIEW')and all(
                    row.get('role')==('user'if index%2==0 else'assistant')
                    for index,row in enumerate(observed_turns)):
                # Canonical native rows opt into exact WEB context. Legacy
                # native role dialects retain their original request contract;
                # never relabel rows beneath their already bound digest.
                request['conversation_context']={'native_operation':operation,
                    'native_request_sha256':request_sha,'turns':copy.deepcopy(observed_turns)}
            facts = _source_facts(payload)
            if facts:
                request['source_facts'] = facts
            if phase in ('SCREENING','ANALYSIS','PENDING_REVIEW')and self.daily_room is not None:
                # An already sealed redundant clarification is not another paid
                # request after a tick/restart. A new answer or actual context
                # remains productive; no discussion-round limit is imposed.
                progress_guard = phase == 'ANALYSIS'
                parsed_setup = False
                try:
                    parsed = parse_reply_for_payload(answer,payload)
                    parsed_setup = phase == 'ANALYSIS' and parsed.get('side') in ('LONG','SHORT')
                except (ReplyIncomplete,KeyError):
                    progress_guard = True
                if progress_guard and not readable_market_hold:
                    from .native_analysis_receipt import refuse_reviewed_no_progress
                    def render_prior(question):
                        from .native_analysis_receipt import question_was_answered
                        if phase in ('ANALYSIS', 'PENDING_REVIEW'):
                            question = chart_only_question(question)
                        if entry_sl:
                            followup = dict(payload, prompt=_entry_sl_question(question), context=active_context)
                            return final_json_prompt(followup, self.native.user_prompt(followup),
                                entry_sl_followup=True, advisory_followup=advisory)
                        rendered=(question if phase=='SCREENING' else
                            self.native.user_prompt(dict(payload,prompt=question,context=active_context)))
                        # Old already-sent questions keep their exact text. A
                        # new footer must never turn a known old answer into
                        # permission to repeat its question after restart.
                        if question_was_answered(payload,observed_turns,context=active_context,
                                rendered_question=rendered,intents=state['followup_intents']):
                            return rendered
                        if phase == 'SCREENING':
                            historical = final_json_prompt(payload, rendered)
                            if question_was_answered(payload, observed_turns, context=active_context,
                                    rendered_question=historical, intents=state['followup_intents']):
                                return historical
                            rendered = screening_clarification_question(payload, rendered, live=True)
                        return final_json_prompt(dict(payload,context=active_context),rendered)
                    refuse_reviewed_no_progress(self.daily_room.store.root,payload,observed_turns,
                        context=active_context,intents=state['followup_intents'],render_question=render_prior,
                        conversation_id=self.daily_room.conversation_id,parsed_setup=parsed_setup)
            # Independently enforce the dialogue-only result protocol, including
            # no foreign symbols, prices or trading authority from the model.
            from .dialogue_service import DialogueError, validate_request, validate_result
            validate_request(request, now=self.wall_clock())
            model_operation=None
            lookup=(phase=='SCREENING' and getattr(self.client,'supports_screening_receipt_lookup',False)is True)
            receipt_turns = observed_turns
            claim = None
            if lookup and self.daily_room is not None:
                from .native_analysis_receipt import bind_screening_review_attempt
                request, claim = bind_screening_review_attempt(self.daily_room.store.root,
                    payload, request, self.bridge.page.url)
                validate_request(request, now=self.wall_clock())
                receipt_turns = request['conversation_context']['turns']
            retained_hold_review = None
            if readable_market_hold and self.daily_room is not None:
                # Reuse only an existing receipt for this same native
                # transcript, room, source context, reply and exact request.
                from .native_analysis_receipt import read_reviews
                matching = [entry['value'] for entry in read_reviews(self.daily_room.store.root, payload)
                    if entry['value'].get('request_id') == request['request_id']]
                if matching:
                    if len(matching) != 1:
                        unknown()
                    retained_hold_review = matching[0]
                    if (retained_hold_review.get('context_sha256') != _digest(active_context)
                            or retained_hold_review.get('transcript_sha256') != _digest(observed_turns)
                            or not 0 < retained_hold_review.get('observed_at', 0) <= self.wall_clock()
                            or {key:value for key,value in retained_hold_review['request'].items()
                                if key != 'deadline_epoch'} != {key:value for key,value in request.items()
                                if key != 'deadline_epoch'}):
                        unknown()
            stored=self.client.completed_screening(request)if lookup else None
            if retained_hold_review is not None:
                response=validate_result(retained_hold_review['response'],request)
            elif stored is not None:
                response=validate_result(stored['result'],request);model_operation=stored['operation']
            else:
                if claim is not None:
                    gate()
                    if not claim():
                        raise DialogueError('DIALOGUE_OPERATION_UNKNOWN')
                response = validate_result(self.client.request(request), request)
                if lookup:
                    stored=self.client.completed_screening(request)
                    if stored is None or stored['result']!=response:
                        raise ValueError('NATIVE_SCREENING_MODEL_RECEIPT_MISSING')
                    model_operation=stored['operation']
            gate()
            if transcript() != observed_turns:
                unknown()
            sealed_review=retained_hold_review
            if (sealed_review is None and phase in ('ANALYSIS','SCREENING','PENDING_REVIEW')
                    and self.daily_room is not None):
                # Persist the actual accepted dialogue result before native
                # final polling can be interrupted. Never synthesize approval
                # while later recovering an uncertain browser outcome.
                from .native_analysis_receipt import persist_review
                sealed_review=persist_review(self.daily_room.store.root, payload, request, response,
                    receipt_turns, context=active_context, observed_at=self.wall_clock(),
                    model_operation=model_operation)
            if evaluation is not None:
                if not response['needs_followup']:
                    question = evaluation.next_material_question()
                    if question is not None:
                        send_followup(question,None,observed_turns,answer,phase)
                        return
            state['reviewed'] = True
            # Interpret only this actual reply. Internal schema/marker data is
            # owned by this transaction, not another JSON demand in WEB chat.
            try:
                output = self.native.exact_json(answer, payload['marker'])
            except (ValueError, TypeError, UnicodeError):
                output = None  # An incomplete parse never becomes an invented setup.
            parse_error = None
            natural_parsed = False
            screening_question = None
            try:
                output = (parse_reviewed_analysis(observed_turns, payload)
                          if advisory and phase == 'ANALYSIS' else parse_reply_for_payload(answer, payload))
                natural_parsed = True
            except (ReplyIncomplete, KeyError) as error:
                parse_error = str(error)
                if parse_error == 'NEUROBRO_LEVEL_PRECISION_UNSUPPORTED':
                    # This transport cannot represent the authored level. Do
                    # not round it or ask Neurobro to move ENTRY/SL to fit.
                    raise ValueError(parse_error) from None
                if parse_error in {'NEUROBRO_INPUT_UNREADABLE', 'NEUROBRO_JSON_SUMMARY_INVALID',
                        'NEUROBRO_JSON_PHASE_MISMATCH',
                        'NEUROBRO_LEVEL_INCOMPLETE', 'NEUROBRO_DECISION_CONFLICT',
                        'NEUROBRO_SETUP_CONDITIONAL', 'NEUROBRO_REVIEW_CONDITIONAL'}:
                    output = None  # Do not fall back to an old/conflicting card.
            if phase=='SCREENING'and response['decision']['action']=='SCREENING':
                # The existing authenticated Mini receipt reads the whole
                # analyst conversation. A text-layout parser cannot overrule
                # that choice merely because it expects a particular heading.
                try:
                    output=screening_interpretation(answer,payload,request,response,receipt_turns)
                    natural_parsed=True;parse_error=None
                except ReplyIncomplete as error:
                    if str(error)not in {'NEUROBRO_SCREENING_EXCLUDED_SYMBOL','NEUROBRO_SCREENING_COUNT_MISMATCH'}:
                        raise
                    output=None;parse_error=str(error)
                    limits=payload['output_schema'].get('properties',{}).get('symbols',{})
                    count=limits.get('minItems',(payload.get('context')or{}).get('requested_count'))
                    capacity=('satu coin'if count==1 else'dua coin'if count==2 else'coin sesuai kapasitas yang diminta')
                    if parse_error=='NEUROBRO_SCREENING_EXCLUDED_SYMBOL':
                        screening_question=screening_excluded_followup(payload,response['decision']['symbols'],count,live=True)
                    else:
                        screening_question=('Kapasitas saat ini meminta '+capacity+'. Pertahankan pilihan yang sudah jelas '
                            'dan lengkapi jumlah coin yang belum terpenuhi, lalu nyatakan pilihan final. '
                            'Belum perlu memberikan level setup sebelum chart coin tersebut dikirim.')
                if parse_error is None and sealed_review is not None and model_operation is not None:
                    from .native_analysis_receipt import read_reviews
                    entries=[entry for entry in read_reviews(self.daily_room.store.root,payload)
                        if entry['value']==sealed_review]
                    room=self.daily_room;day=getattr(room,'day',None);room_id=getattr(room,'room_id',None)
                    if len(entries)!=1:
                        unknown()
                    if day is not None or room_id is not None:
                        if (type(day)is not str or day!=operation[:10]or type(room_id)is not str
                                or re.fullmatch('[a-f0-9]{32}',room_id)is None
                                or request['conversation_id']!='neurobro:'+day+':'+room_id):
                            unknown()
                        state['screening_interpretation']={'kind':'NATIVE_SCREENING_INTERPRETATION_V1',
                            'operation':operation,'request_sha256':request_sha,'payload_sha256':payload_digest,
                            'assistant_sha256':reply_sha,'room':{'day':day,'room_id':room_id,
                                'url':self.bridge.page.url},'turns':copy.deepcopy(receipt_turns),
                            'observed_at':sealed_review['observed_at'],'review_receipt':copy.deepcopy(entries[0])}
            if review_top50 and phase == 'ANALYSIS' and not natural_parsed:
                output = None
            complete = type(output) is dict and set(required).issubset(output)
            expected_symbol = (payload.get('context') or {}).get('symbol')
            if complete and phase in ('ANALYSIS', 'PENDING_REVIEW') and output.get('symbol') != expected_symbol:
                output, complete, parse_error = None, False, 'NEUROBRO_FOREIGN_COIN'
            required_question = screening_question
            action = response['decision']['action']
            if review_top50 and response['reason'] != 'DIALOGUE_DECISION':
                raise ReplyIncomplete('NEUROBRO_CLARIFICATION_NO_PROGRESS')
            if complete and natural_parsed and phase == 'ANALYSIS' and (
                    action == 'HOLD' and output.get('side') != 'HOLD'
                    or action == 'COMPLETE' and output.get('side') == 'HOLD'
                        and not (terminal_market_hold or readable_market_hold)):
                complete, output, parse_error = False, None, 'NEUROBRO_DECISION_CONFLICT'
            if (complete and natural_parsed and phase == 'PENDING_REVIEW'
                    and action in {'TAHAN', 'BATALKAN'} and action != output.get('decision')):
                complete, output, parse_error = False, None, 'NEUROBRO_DECISION_CONFLICT'
            if (phase == 'SCREENING' and not complete and not response['needs_followup']and required_question is None
                    and self.prompt_cache is not None):
                limits = payload.get('output_schema', {}).get('properties', {}).get('symbols', {})
                target = limits.get('minItems')
                count = str(target) + ' ' if type(target) is int else ''
                required_question = ('Mohon ringkas ' + count + 'coin pilihanmu sesuai kapasitas '
                    'yang diminta dalam bentuk COIN: simbol USDT Perpetual. '
                    'Jangan sertakan coin pembanding sebagai pilihan.')
            if phase == 'POST_TRADE_EVALUATION' and not complete and not response['needs_followup']:
                required_question = ('Mohon pertegas penilaian historis berdasarkan bukti yang tersedia: '
                    'PENILAIAN SETUP: SESUAI BUKTI, TIDAK SESUAI BUKTI, atau BELUM CUKUP BUKTI. '
                    'Jangan membuat setup atau transaksi baru.')
            if phase in ('ANALYSIS', 'PENDING_REVIEW') and not complete and not response['needs_followup']:
                # A model HOLD/COMPLETE decision cannot replace the native
                # marker/schema binding. Ask the WEB author to restate its own
                # answer; never turn an unbound fragment into a local setup.
                required_question = ('Bagian mana dari lampiran yang belum terbaca atau tidak konsisten?'
                    if parse_error == 'NEUROBRO_INPUT_UNREADABLE' else
                    'Ringkas COIN dan keputusan TAHAN/BATALKAN untuk order ini.'
                    if phase == 'PENDING_REVIEW' else FINAL_SETUP_JSON_REQUEST)
                if entry_sl and not advisory and phase == 'ANALYSIS' and parse_error == 'NEUROBRO_SETUP_CONDITIONAL':
                    # A valid JSON price does not establish whether a condition
                    # has been met. Keep Neurobro in charge of the decision.
                    required_question = 'Bagaimana status syarat konfirmasi ENTRY yang kamu sebutkan?'
                if (review_top50 and phase == 'ANALYSIS' and parse_error == 'NEUROBRO_INPUT_UNREADABLE'
                        and re.search(r'\b(?:tidak|belum)\s+ada\s+data\s+lampiran\s+yang\s+tervalidasi\b',
                                      answer, re.I)
                        and re.search(r'\b(?:acuan|snapshot)\s+\d{2}:\d{2}\s+UTC\b',answer,re.I)):
                    required_question = _SNAPSHOT_UTC_CLARIFICATION
            legacy_complete = complete and self.prompt_cache is None and not natural_parsed and parse_error not in {
                'NEUROBRO_INPUT_UNREADABLE', 'NEUROBRO_DECISION_CONFLICT', 'NEUROBRO_SETUP_CONDITIONAL'} and (
                    phase != 'ANALYSIS' or output.get('side') == 'HOLD')
            clear_market_hold = (phase == 'ANALYSIS' and natural_parsed and complete
                and parse_error is None and output.get('side') == 'HOLD'
                and (terminal_market_hold or (readable_market_hold and action == 'CLARIFY'
                     and generic_attachment_question(response['decision']['question']))))
            if (review_top50 and phase == 'ANALYSIS' and natural_parsed and complete
                    and parse_error is None and output.get('side') == 'HOLD' and action == 'CLARIFY'):
                from .ranked_market_hold import answered_limit_hold
                clear_market_hold = (clear_market_hold or advisory and author_market_hold(
                    answer, expected_symbol, readable_hold_caveats=True) or answered_limit_hold(
                        observed_turns, expected_symbol, response['decision']['question']))
            # A clear author market HOLD ends this coin's analysis. Keep the
            # actual Mini CLARIFY receipt intact; future setup/size questions
            # cannot turn Neurobro's present no-entry decision into a debate.
            if (review_top50 and stale_review and complete and output.get('side') in ('LONG', 'SHORT')
                    and action == 'COMPLETE' and not response['needs_followup']):
                # Reviewing historical attachments never makes a setup current.
                refresh_for_setup()
                return
            if required_question is None and (not response['needs_followup'] or legacy_complete or clear_market_hold):
                state.update(phase='ACCEPT', accepted_reply_sha256=reply_sha,
                    accepted_output=copy.deepcopy(output) if complete else None)
                return
            if required_question is not None:
                # Required format/price clarification keeps the actual Mini
                # result and the original Neurobro answer untouched.
                question = required_question
            else:
                question = response['decision']['question']
                if response['decision']['action'] != 'CLARIFY' or not question:
                    unknown()
                # Legacy Mini results remain immutable internal evidence. Apply
                # today's WEB policy only after clear-market-HOLD suppression.
                # Ask Neurobro to restate its own current decision rather than
                # sending an old budget/sizing request or inventing any level.
                from .dialogue_service import DialogueError, validate_web_question
                if phase == 'SCREENING':
                    question = screening_clarification_question(payload, question, live=True)
                try:
                    question=validate_web_question(question, request)
                except DialogueError:
                    if phase == 'ANALYSIS':
                        question = ('Mohon pertegas keputusan akhir untuk coin yang sedang dibahas. '
                            + FINAL_SETUP_JSON_REQUEST)
                    elif phase == 'PENDING_REVIEW':
                        question = ('Mohon pertegas COIN dan KEPUTUSAN TAHAN/BATALKAN untuk '
                            'order yang sama berdasarkan chart terbaru. Pertahankan parameter order; '
                            'jika bahan belum terbaca, jelaskan bagian yang perlu diperbaiki.')
                    elif phase == 'POST_TRADE_EVALUATION':
                        question = ('Mohon pertegas penilaian historis berdasarkan bukti yang tersedia: '
                            'PENILAIAN SETUP: SESUAI BUKTI, TIDAK SESUAI BUKTI, atau BELUM CUKUP BUKTI. '
                            'Ini evaluasi historis, bukan setup atau transaksi baru.')
                    else:
                        question = ('Mohon ringkas coin pilihanmu sesuai kapasitas yang diminta '
                            'dalam bentuk COIN: simbol USDT Perpetual.')
            if phase == 'SCREENING':
                question = final_json_prompt(payload, question)
            if phase in ('ANALYSIS', 'PENDING_REVIEW'):
                question = chart_only_question(question)
            if advisory and phase == 'ANALYSIS':
                # A new chart or a different wording cannot reopen a question
                # already posted for this operation, including after restart.
                if any('?' in turn['text'].split('\n', 1)[0] for turn in observed_turns[2::2]):
                    raise ReplyIncomplete('NEUROBRO_CLARIFICATION_NO_PROGRESS')
                question = _open_analysis_question(question, answer, parse_error, complete)
            elif entry_sl and phase == 'ANALYSIS':
                question = _entry_sl_question(question)
            if (review_top50 and generic_attachment_question(question)
                    and any(generic_attachment_question(row.get('text')) for row in observed_turns[2::2])):
                # Formatting, markers or refreshed file receipts cannot make
                # this already-answered generic prompt productive after restart.
                raise ReplyIncomplete('NEUROBRO_CLARIFICATION_NO_PROGRESS')
            if review_top50 and any(row.get('text') == question or
                    row.get('text', '').startswith(question + '\n') for row in observed_turns[2::2]):
                raise ReplyIncomplete('NEUROBRO_CLARIFICATION_NO_PROGRESS')
            if (question in state['asked_questions']or phase=='SCREENING'and any(
                    row.get('role')==observed_turns[0].get('role')
                    and _same_text(row.get('text'),question)for row in observed_turns)):
                if complete and (phase != 'ANALYSIS' or clear_market_hold):
                    state.update(phase='ACCEPT', accepted_reply_sha256=reply_sha,
                        accepted_output=copy.deepcopy(output))
                    return
                if phase == 'SCREENING':
                    raise ReplyIncomplete('NEUROBRO_CLARIFICATION_NO_PROGRESS')
            state['asked_questions'].append(question)
            send_followup(question, market, observed_turns, answer, phase)

        def final_answer():
            if self.bridge.page.url != state['url']:
                unknown()
            # A send may have only its user turn visible while the reply starts.
            turns = transcript(allow_pending=True)
            offset = len(state['prefix'])
            if len(turns) > offset + 2 or turns[:offset] != state['prefix']:
                unknown()
            if len(turns) < offset + 2 or turns[offset+1].get('complete') is not True:
                return None
            if (turns[offset].get('role') != state['prefix'][0].get('role')
                    or not _same_text(turns[offset].get('text'), state['question'])
                    or turns[offset+1].get('role') != state['prefix'][1].get('role')):
                unknown()
            answer = turns[offset+1].get('text')
            if (type(answer) is not str or not answer
                    or len(answer.encode()) > self.native.MAX_ANSWER):
                unknown()
            return answer

        terminal_check_at,terminal_sample,terminal_reads=started,None,0
        def delegated_answer(prompt, attachment_names=()):
            nonlocal terminal_check_at,terminal_sample,terminal_reads
            if self.clock() >= until:
                unknown()
            if delivery is not None:
                attachment_names = delivery.attachment_names(attachment_names)
            if not state['turn_names']:
                # The native initial Send has returned and answer polling began.
                display('ANALYZE')
                state.update(prompt=prompt, attachments=attachment_names)
                state['turn_names'] = [list(attachment_names)]
            answer = (final_answer() if state['prefix'] is not None
                      else original_answer(prompt, attachment_names))
            if state['phase'] == 'ACCEPT':
                gate()
                if answer is not None and hashlib.sha256(answer.encode()).hexdigest() != state['accepted_reply_sha256']:
                    unknown()
                return answer
            state['previous'] = answer
            # The native reader already requires the actual completion footer,
            # and review binds the live transcript before and after Mini. The
            # unchanged native ask loop owns its three stable final polls; do
            # not repeat those full daily-history reads before calling Mini.
            if answer is None:
                if (_received is None and self.daily_room is not None
                        and set(payload.get('output_schema',{}).get('required',[]))=={'symbols'}
                        and self.clock()>=terminal_check_at):
                    # One passive sample per second; the ordinary deadline and
                    # dispatch gates still apply. A failed WEB response is not
                    # an assistant answer, a market HOLD, or proof of NOT_SENT.
                    terminal_check_at=self.clock()+1.0
                    gate()
                    from .native_received_screening import live_terminal_sample
                    sampled=live_terminal_sample(self.daily_room,payload,prompt)
                    terminal_reads=terminal_reads+1 if sampled is not None and sampled==terminal_sample else int(sampled is not None)
                    terminal_sample=sampled
                    if terminal_reads>=4:
                        raise self.native.OutcomeUnknown('NEUROBRO_WEB_PROCESSING_FAILED')
                return None
            if state['initial_url'] is None:
                state['initial_url'] = self.bridge.page.url
            review(answer)
            return answer if state['phase'] == 'ACCEPT' else None

        def operation_exact_json(answer, marker):
            # The real native ask calls exact_json inside its return statement,
            # before this wrapper can inspect that result. Project only the
            # already accepted, actually observed reply for this operation;
            # every other answer/marker still uses the original native parser.
            if (state['phase'] == 'ACCEPT' and marker == payload['marker']
                    and state['accepted_output'] is not None and type(answer) is str
                    and hashlib.sha256(answer.encode()).hexdigest() == state['accepted_reply_sha256']):
                return copy.deepcopy(state['accepted_output'])
            return original_exact_json(answer, marker)

        if evaluation is not None:
            try:
                gate()
                chart_images,chart_evidence = evaluation.prepare_room()
                gate()
                from .native_evaluation_browser import HistoricalFileDelivery
                delivery = HistoricalFileDelivery(evaluation,gate).install()
            except BaseException:
                evaluation.close()
                raise
        elif file_mode:
            delivery = NativeDataFileDelivery(self.bridge, self.native, gate,
                wall_clock=self.wall_clock,
                archive_root=self.daily_room.store.root if self.daily_room is not None else None,
                retain_review_context=review_top50).install()
            if _received is not None:
                # Legacy turns still require their actual CSV tiles. New
                # turns and mixed continuations use their own bound PNG pair.
                for names in state['turn_names']:
                    if (len(names) not in (2, 4) or len(set(names)) != len(names)
                            or any(not name.endswith('.png') for name in names[:2])
                            or any(not name.endswith('.csv') for name in names[2:])):
                        unknown()
                    delivery.register_turn(names)
        self.bridge._answer = delegated_answer
        self.native.exact_json = operation_exact_json
        try:
            if _received is None and self.prompt_cache is not None and self.prompt_cache.read(payload) is None:
                # Draft once before the native Send. The durable render receipt
                # makes DailyRoom and native receipt checks see identical bytes.
                try:
                    gate(check_material=True)
                    required = payload.get('output_schema', {}).get('required', [])
                    phase = _phase(payload, required)
                    prompt = payload['prompt']
                    market = None if phase in ('SCREENING', 'POST_TRADE_EVALUATION') else self.converter(
                        payload['context'], now=self.wall_clock())
                    identity = _digest({'kind': 'MINI_COMPOSE_V1', 'payload_sha256': payload_digest})
                    compose = {'schema_version': 1, 'request_id': identity,
                        'conversation_id': 'compose:' + hashlib.sha256(payload['operation'].encode()).hexdigest(),
                        'phase': 'COMPOSE_' + phase, 'reply': prompt,
                        'reply_sha256': hashlib.sha256(prompt.encode()).hexdigest(),
                        'market_context': market,
                        'gate': {'robot_on': True, 'native_dispatch_verified': True},
                        'deadline_epoch': self.wall_clock() + min(90.0, until - self.clock())}
                    facts = _source_facts(payload)
                    if facts: compose['source_facts'] = facts
                    from .dialogue_service import validate_request
                    validate_request(compose, now=self.wall_clock())
                    display('COMPOSE')
                    question, refusal = _compose_question(self.client, compose)
                    gate(check_material=True)
                    _store_new_composed_prompt(self.prompt_cache, payload, question, identity)
                    if refusal is not None:
                        logger.warning('COMPOSE_ANALYSIS reused native source prompt after %s; payload_sha256=%s',
                            refusal, payload_digest)
                    gate(check_material=True)
                except Exception:
                    raise self.native.NotSubmitted('UNAVAILABLE') from None
            # The original native implementation still sends the first prompt,
            # waits for stable completion and creates the FINAL receipt/hash/ID.
            try:
                gate(check_material=_received is None)
            except Exception:
                status = self.bridge.status()
                raise self.native.NotSubmitted(status if status in
                    {'LOGIN_REQUIRED', 'CHALLENGE_REQUIRED'} else 'UNAVAILABLE') from None
            def final_dispatch():
                if dispatch_check() is not True: return False
                rendered = _render_web_prompt(self.native, payload)
                if (self.daily_room is not None and getattr(self.client, 'supports_screening_receipt_lookup', False) is True
                        and _phase(payload, payload['output_schema']['required']) == 'SCREENING'):
                    from .native_analysis_receipt import arm_screening_reviews
                    arm_screening_reviews(self.daily_room.store.root, payload, rendered)
                    return dispatch_check() is True
                if evaluation is not None:
                    evaluation.before_send(self.native.user_prompt(payload),
                        transcript=self.daily_room.full_turns())
                    return dispatch_check() is True
                return True
            if _received is None:
                # A cached legacy draft is readable evidence but cannot become
                # a new WEB upload/Send under the current privacy contract.
                try:
                    _render_web_prompt(self.native, payload)
                except ValueError:
                    raise self.native.NotSubmitted('UNAVAILABLE') from None
                display('SEND')
                result = self.bridge.ask(payload, final_dispatch, chart_images=chart_images,
                    chart_evidence=chart_evidence, deadline=deadline, receipt_callback=None)
            else:
                # Resume only the already received owned turn. The unchanged
                # delegated review/fresh-material/followup closures above own
                # every subsequent discussion and Send. Never call DOM.ask:
                # its initial fresh/fill/upload/click has already happened.
                from .native_received_continuation import poll_received
                if transcript() != _received['rows']:
                    unknown()
                result = poll_received(self.bridge, self.native, payload,
                    state['prompt'], state['attachments'], until=until)
            if state['accepted_output'] is not None:
                if (type(result) is not dict or type(result.get('assistant_text')) is not str
                        or hashlib.sha256(result['assistant_text'].encode()).hexdigest()
                            != state['accepted_reply_sha256']):
                    unknown()
                result = {**result, 'output': copy.deepcopy(state['accepted_output'])}
            if state['followup_intents']:
                try:
                    gate()
                    if (type(result) is not dict or type(result.get('assistant_text')) is not str
                            or not result['assistant_text']
                            or type(result.get('response_id')) is not str
                            or re.fullmatch(r'[A-Za-z0-9_.:-]{1,160}', result['response_id']) is None
                            or result['assistant_text'] != final_answer()):
                        unknown()
                    for intent in state['followup_intents']:
                        if (_received is not None and _digest(intent)
                                in _received['completed_intents']):
                            continue
                        complete = {**intent, 'intent_sha256': _digest(intent),
                            'response_id': result['response_id'],
                            'final_reply_sha256': hashlib.sha256(result['assistant_text'].encode()).hexdigest()}
                        if self.followup_receipt(stage='COMPLETE', receipt=copy.deepcopy(complete),
                                deadline=until) is not True:
                            unknown()
                    gate()
                    # The unchanged native receipt code owns the final response
                    # ID and answer. Its existing worker journal receives the
                    # PNG receipts actually attached to that final discussion.
                    result = {**result, 'chart_evidence': copy.deepcopy(state['bound_charts'])}
                except Exception:
                    unknown()
            elif (_received is not None and state['accepted_output'] is not None
                    and state['accepted_output'].get('side') == 'HOLD'):
                # A received HOLD can finish without any new Send. Retain the
                # original, positively witnessed chart receipts from the seed.
                result = {**result, 'chart_evidence': copy.deepcopy(state['bound_charts'])}
            if evaluation is not None:
                result = {**result,'chart_evidence':evaluation.complete(result)}
            if self.native_turn_batch is not None:
                self.native_turn_batch.evidence('COMPLETE')
            if state['screening_interpretation']is not None:
                if hashlib.sha256(result['assistant_text'].encode()).hexdigest()!=state['screening_interpretation']['assistant_sha256']:
                    unknown()
                result={**result,'screening_interpretation':copy.deepcopy(state['screening_interpretation'])}
            return result
        except BaseException as error:
            try:
                from .native_turn_batch import retain_return_failure
                root = self.daily_room.store.path.parent if self.daily_room is not None else None
                retain_return_failure(root, payload, state, self.clock(), until, error)
                if self.native_turn_batch is not None:
                    self.native_turn_batch.evidence('FAILURE')
            except BaseException:
                pass
            raise
        finally:
            self._office_dialogue = None
            self.bridge._answer = original_answer
            self.native.exact_json = original_exact_json
            if delivery is not None:
                delivery.close()
            if evaluation is not None:
                evaluation.close()


def install_native_bridge(bridge, *, fresh_charts=None, followup_receipt=None, archive_root=None,
                          dialogue_timeout_seconds=OWNER_DIALOGUE_TIMEOUT_SECONDS):
    """An unconfigured additive hook preserves the existing production bridge."""
    if (fresh_charts is not None and not callable(fresh_charts)
            or followup_receipt is not None and not callable(followup_receipt)):
        raise ValueError('NATIVE_FOLLOWUP_CONFIGURATION_UNVERIFIED')
    path = os.environ.get('HARUN_AGENT_DIALOGUE_SOCKET')
    token = os.environ.get('HARUN_AGENT_DIALOGUE_TOKEN_FILE')
    if not path and not token:
        if fresh_charts is not None or followup_receipt is not None:
            raise ValueError('NATIVE_DIALOGUE_CONFIGURATION_UNVERIFIED')
        return bridge
    if not path or not token:
        raise ValueError('NATIVE_DIALOGUE_CONFIGURATION_UNVERIFIED')
    if isinstance(bridge, DelegatedDOMBridge):
        if (fresh_charts is not None and bridge.fresh_charts is not fresh_charts
                or followup_receipt is not None and bridge.followup_receipt is not followup_receipt):
            raise ValueError('NATIVE_FOLLOWUP_CONFIGURATION_UNVERIFIED')
        return bridge
    from .dialogue_client import DialogueClient
    daily_room = None
    native_turn_batch = None
    if archive_root is not None:
        if dialogue_timeout_seconds != OWNER_DIALOGUE_TIMEOUT_SECONDS:
            raise ValueError('NATIVE_DIALOGUE_TIMEOUT_UNVERIFIED')
        bridge.timeout = dialogue_timeout_seconds
        from .native_daily_room import DailyRoom
        from .native_turn_batch import install_native_turn_batch
        native = importlib.import_module(type(bridge).__module__)
        native_turn_batch = install_native_turn_batch(bridge, native, archive_root)
        daily_room = DailyRoom(bridge, native, archive_root)
    return DelegatedDOMBridge(bridge, DialogueClient(path, token),
        fresh_charts=fresh_charts, followup_receipt=followup_receipt,
        daily_room=daily_room, native_turn_batch=native_turn_batch,
        compose_enabled=archive_root is not None)
