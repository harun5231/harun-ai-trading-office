"""Read historical material custody from the existing native private archive.

This module never captures charts, contacts a provider, or creates receipts.
It accepts only the actor's owned capture lookup and verifies historical
bytes with the existing website-capture validator. There is intentionally no scan of Chromium/profile roots
and no fallback from a missing delivery receipt to a claim of upload success.
Initial turns join actual prepared files, native transcript/Mini review and the
authenticated worker completion; none is relabelled as a follow-up Send receipt.
"""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from .trade_evaluation_evidence import digest, need, project_native_archive, INITIAL_CUSTODY

CAPTURE_INDEX = 'historical-capture-index'
CAPTURE_INDEX_PROTOCOL = 'NATIVE_OWNED_HISTORICAL_CAPTURE_LOOKUP_V1'
_PNG_FIELDS = ('source', 'symbol', 'timeframe', 'captured_at', 'sha256', 'bytes')


def _index_identity(payload, evidence):
    from agent.native_chart_followup import sha
    core = [{k: r[k] for k in _PNG_FIELDS} for r in evidence]
    need([r['timeframe'] for r in core] == ['15m', '1h'],
        'EVALUATION_HISTORICAL_PNG_REQUIRED')
    identity = dict(marker=payload['marker'], request_sha256=payload['request_sha256'], evidence=core)
    need(type(identity['marker']) is str and identity['marker'] and
        type(identity['request_sha256']) is str and
        re.fullmatch(r'[a-f0-9]{64}', identity['request_sha256']) is not None,
        'EVALUATION_ARCHIVE_REQUEST_MISMATCH')
    return identity, sha(identity) + '.json'


def _subdirectory(parent, name, *, create=False):
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
            os.fsync(parent)
        except FileExistsError:
            pass
    directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    info = os.fstat(directory)
    if not (stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and
            stat.S_IMODE(info.st_mode) == 0o700):
        os.close(directory)
        raise ValueError('EVALUATION_ARCHIVE_NOT_PRIVATE')
    return directory


def record_capture_lookup(archive_root, result, payload):
    """Index an existing verified capture; this is not a delivery receipt.

    Called only by the admitted native capture path after its website sidecar
    is durably written. Capture has marker/hash/context, not an operation ABI.
    The reader later binds those facts to its immutable native request row.
    Identical repeated records are harmless; changed records are not replaced.
    """
    from agent.native_chart_followup import _directory, _private_file, pairs, canonical, sha, MAX_BYTES
    from agent.native_chart_capture import WEBSITE_SIDECAR
    from agent.binance_website_chart import SOURCE
    need(type(result) is dict and set(result) == {'paths', 'evidence'} and
        type(result['paths']) is list and len(result['paths']) == 2 and
        type(result['evidence']) is list and len(result['evidence']) == 2,
        'EVALUATION_OWNED_CAPTURE_NOT_FOUND')
    root = Path(archive_root)
    paths = [Path(p) for p in result['paths']]
    need(root.is_absolute() and '..' not in root.parts and
        all(p.is_absolute() and '..' not in p.parts and root in p.parents for p in paths) and
        paths[0] != paths[1] and paths[0].parent == paths[1].parent,
        'EVALUATION_ARCHIVE_PATH_INVALID')
    identity, name = _index_identity(payload, result['evidence'])
    parent = _directory(root)
    directory = os.dup(parent)
    index = None
    try:
        for component in paths[0].parent.relative_to(root).parts:
            child = _subdirectory(directory, component)
            os.close(directory)
            directory = child
        raw_sidecar = _private_file(directory, WEBSITE_SIDECAR, MAX_BYTES)
        sidecar = json.loads(raw_sidecar, object_pairs_hook=pairs)
        need(sidecar.get('source') == SOURCE and sidecar.get('schema_version') == 2 and
            sidecar.get('marker') == identity['marker'] and
            sidecar.get('request_sha256') == identity['request_sha256'] and
            sidecar.get('legacy_evidence') == identity['evidence'] and
            sidecar.get('native_context_canonical_sha256') == sha(payload['context']),
            'EVALUATION_ARCHIVE_SIDECAR_MISMATCH')
        for path, witness in zip(paths, identity['evidence']):
            raw = _private_file(directory, path.name, 16 * 1024 * 1024)
            need(len(raw) == witness['bytes'] and hashlib.sha256(raw).hexdigest() == witness['sha256'],
                'EVALUATION_HISTORICAL_PNG_MISMATCH')
        value = dict(protocol=CAPTURE_INDEX_PROTOCOL, identity=identity,
            paths=[str(p.relative_to(root)) for p in paths],
            native_context_sha256=sidecar['native_context_canonical_sha256'],
            sidecar_sha256=hashlib.sha256(raw_sidecar).hexdigest())
        raw = canonical(value)
        need(0 < len(raw) <= MAX_BYTES, 'EVALUATION_ARCHIVE_INDEX_INVALID')
        index = _subdirectory(parent, CAPTURE_INDEX, create=True)
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600, dir_fd=index)
        except FileExistsError:
            need(_private_file(index, name, MAX_BYTES) == raw,
                'EVALUATION_ARCHIVE_INDEX_CHANGED')
        else:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(index)
        return value
    finally:
        if index is not None:
            os.close(index)
        os.close(directory)
        os.close(parent)


def lookup_capture_paths(archive_root, operation, request, response):
    """Read only the deterministic index produced by record_capture_lookup."""
    from agent.native_chart_followup import _directory, _private_file, pairs, canonical, MAX_BYTES
    from agent.native_chart_capture import WEBSITE_SIDECAR
    root = Path(archive_root)
    payload = json.loads(request['request_body'], object_pairs_hook=pairs)
    need(payload.get('operation') == operation, 'EVALUATION_ARCHIVE_REQUEST_MISMATCH')
    payload['request_sha256'] = request['request_sha256']
    charts = json.loads(response['chart_evidence'], object_pairs_hook=pairs)
    identity, name = _index_identity(payload, charts)
    parent = _directory(root)
    index = directory = None
    try:
        try:
            index = _subdirectory(parent, CAPTURE_INDEX)
            raw = _private_file(index, name, MAX_BYTES)
        except FileNotFoundError:
            raise ValueError('EVALUATION_OWNED_CAPTURE_NOT_INDEXED') from None
        value = json.loads(raw, object_pairs_hook=pairs)
        need(type(value) is dict and set(value) == {'protocol', 'identity', 'paths',
            'native_context_sha256', 'sidecar_sha256'} and raw == canonical(value) and
            value['protocol'] == CAPTURE_INDEX_PROTOCOL and value['identity'] == identity and
            type(value['paths']) is list and len(value['paths']) == 2,
            'EVALUATION_ARCHIVE_INDEX_INVALID')
        relative = [Path(p) for p in value['paths']]
        need(all(not p.is_absolute() and '..' not in p.parts and p.parts for p in relative)
            and relative[0] != relative[1] and relative[0].parent == relative[1].parent,
            'EVALUATION_ARCHIVE_PATH_INVALID')
        directory = os.dup(parent)
        for component in relative[0].parent.parts:
            child = _subdirectory(directory, component)
            os.close(directory)
            directory = child
        raw_sidecar = _private_file(directory, WEBSITE_SIDECAR, MAX_BYTES)
        sidecar = json.loads(raw_sidecar, object_pairs_hook=pairs)
        need(hashlib.sha256(raw_sidecar).hexdigest() == value['sidecar_sha256'] and
            sidecar.get('native_context_canonical_sha256') == value['native_context_sha256'] and
            sidecar.get('legacy_evidence') == identity['evidence'] and
            sidecar.get('request_sha256') == identity['request_sha256'] and
            sidecar.get('marker') == identity['marker'], 'EVALUATION_ARCHIVE_INDEX_CHANGED')
        return [str(root / p) for p in relative]
    finally:
        for fd in (directory, index, parent):
            if fd is not None:
                os.close(fd)


def _context(sidecar, payload):
    """Reconstruct only facts the existing ActorCharts may have refreshed."""
    from agent.native_chart_followup import sha, native_snapshot
    context = deepcopy(payload['context'])
    if sidecar.get('native_context_canonical_sha256') != sha(context):
        public = sidecar['public_market_context']
        context.update(source='Binance Futures', symbol=public['symbol'],
            fetched_at=public['observed_at'], server_time=public['server_time_ms'],
            mark_price=dict(price=public['mark_price'], time=public['mark_time_ms']),
            quantity_unit='base_asset', timeframes={tf: dict(symbol=public['symbol'],
                timeframe=tf, candles=deepcopy(public['candles'][tf]) +
                    [deepcopy(public['running_candles'][tf])]) for tf in ('15m', '1h')})
        if sidecar.get('native_context_canonical_sha256') != sha(context):
            # ActorCharts constructs a fresh Market ABI rather than retaining
            # original account/risk metadata. The converted public server time
            # is already that snapshot's final collection clock. Reuse the
            # same constructor and only the three ActorCharts-preserved keys;
            # the immutable capture hash must prove every reconstructed byte.
            context = native_snapshot(dict(public,
                collection_finished_server_time_ms=public['server_time_ms']),
                now=public['observed_at'])
            for key in ('pending_review', 'pending_order_context', 'material_contract'):
                if key in payload['context']:
                    context[key] = deepcopy(payload['context'][key])
    need(sidecar.get('native_context_canonical_sha256') == sha(context),
        'EVALUATION_HISTORICAL_CONTEXT_MISMATCH')
    return context


def _has_followup(root, operation, request_sha):
    """Any owned leaf, including malformed/unknown leaves, selects strict legacy validation."""
    from agent.native_chart_followup import _directory, sha
    parent=_directory(root);directory=None
    try:
        try:directory=_subdirectory(parent,'dialogue-200-followup')
        except FileNotFoundError:return False
        key=sha(dict(operation=operation,request_sha256=request_sha))
        return any(name.startswith(key)for name in os.listdir(directory))
    finally:
        if directory is not None:os.close(directory)
        os.close(parent)


def _initial_review(value, operation, wire_sha, *, public, reply_sha, received_at=None):
    """Validate an actual persist_review attestation, not invented transcript rows."""
    import math
    from agent.native_analysis_receipt import KIND
    from agent.native_chart_followup import sha
    from agent.dialogue_service import validate_result
    fields={'schema_version','kind','operation','request_sha256','payload_sha256','request_id',
        'reply_sha256','context_sha256','conversation_id','phase','request','response',
        'transcript_sha256','observed_at'}
    need(type(value)is dict and set(value)==fields and type(value['schema_version'])is int and value['schema_version']==1
        and value['kind']==KIND and value['operation']==operation and value['request_sha256']==wire_sha
        and value['phase']=='ANALYSIS' and value['reply_sha256']==reply_sha
        and all(type(value[k])is str and re.fullmatch('[a-f0-9]{64}',value[k])
            for k in('payload_sha256','request_id','reply_sha256','context_sha256','transcript_sha256'))
        and type(value['observed_at'])in(int,float)and math.isfinite(value['observed_at'])and value['observed_at']>0,
        'EVALUATION_INITIAL_REVIEW_INVALID')
    request,response=value['request'],value['response']
    need(type(request)is dict and request.get('phase')=='ANALYSIS'
        and request.get('request_id')==value['request_id']
        and request.get('conversation_id')==value['conversation_id']
        and request.get('reply_sha256')==reply_sha and type(request.get('reply'))is str
        and hashlib.sha256(request['reply'].encode()).hexdigest()==reply_sha
        and request.get('market_context')==public
        and request.get('gate')==dict(robot_on=True,native_dispatch_verified=True)
        and sha(dict(operation=operation,request_sha256=wire_sha,reply_sha256=reply_sha,
            phase='ANALYSIS',transcript_sha256=value['transcript_sha256']))==value['request_id'],
        'EVALUATION_INITIAL_REVIEW_INVALID')
    try:validate_result(response,request)
    except Exception:raise ValueError('EVALUATION_INITIAL_REVIEW_INVALID')from None
    need(response.get('needs_followup')is False and response.get('decision',{}).get('action')=='COMPLETE',
        'EVALUATION_INITIAL_REVIEW_NOT_TERMINAL')
    if received_at is not None:
        need(type(received_at)in(int,float)and math.isfinite(received_at)
            and value['observed_at']<=received_at,'EVALUATION_INITIAL_RECEIVE_TIME_MISMATCH')
    return value


def _initial_material(prepared, review, prompt, *, context_sha, public, observed_at):
    from agent.native_chart_followup import sha
    need(prepared['context_sha256']==review['context_sha256']==context_sha
        and prepared['material_payload_sha256']==review['payload_sha256']==prompt['payload_sha256']
        and prepared['rendered_prompt_sha256']==prompt['rendered_sha256']
        and prepared['observed_at']<=review['observed_at'], 'EVALUATION_INITIAL_MATERIAL_MISMATCH')
    return dict(kind=INITIAL_CUSTODY,operation=prepared['operation'],request_sha256=prepared['request_sha256'],
        marker=prepared['marker'],chart_evidence=deepcopy(prepared['chart_evidence']),
        attachment_names=list(prepared['attachment_names']),
        prompt_sha256=hashlib.sha256(prompt['rendered_prompt'].replace('\r\n','\n').strip().encode()).hexdigest(),
        context_sha256=context_sha,projected_context_sha256=sha(public),observed_at=observed_at)


def read_initial_custody(root, operation, request, response, *, context, sidecar, csv_files, png_names):
    """Initial transport completion and actual native review, all read-only.

    BrowserActor returns bridge.ask directly; the authenticated worker's genuine
    response is the completion authority. PREPARED_NOT_SUBMITTED alone is never
    treated as Send. The persisted review attests the native transcript checked
    before and after Mini. The original receipt determines which tiles were sent.
    """
    from agent.native_analysis_material import read_prepared, prefix as prepared_prefix
    from agent.native_analysis_receipt import read_reviews
    from agent.native_prompt_composition import PromptCompositionCache, canonical
    from agent.native_chart_followup import _directory, _private_file, sha
    payload=json.loads(request['request_body']);payload['request_sha256']=request['request_sha256']
    need(payload.get('operation')==operation and request.get('operation')==response.get('operation')==operation
        and request.get('provider')==payload.get('provider')=='NEUROBRO_WEB'
        and request.get('contract_version')==payload.get('contract_version')=='neurobro-browser-decision-v2'
        and request.get('marker')==payload.get('marker')
        and hashlib.sha256(request['request_body'].encode()).hexdigest()==request['request_sha256']
        and type(response.get('assistant_text'))is str
        and hashlib.sha256(response['assistant_text'].encode()).hexdigest()==response.get('assistant_sha256'),
        'EVALUATION_INITIAL_PROVIDER_RECEIPT_MISMATCH')
    material_payload=deepcopy(payload);material_payload['context']=deepcopy(context)
    charts=json.loads(response['chart_evidence']);public=sidecar['public_market_context']
    expected_names=png_names+[row['name']for row in csv_files]
    receipts=[{**{key:value for key,value in row.items()if key!='buffer'},'bytes':len(row['buffer'])}for row in csv_files]
    prepared=[row for row in read_prepared(root,material_payload)
        if row['value']['chart_evidence']==charts and row['value']['context_sha256']==sha(context)
        and ((row['value']['attachment_names'],row['value']['csv_receipts'])==
             ((png_names,[]) if row['value']['schema_version']==2 else (expected_names,receipts)))]
    need(len(prepared)==1,'EVALUATION_INITIAL_PREPARED_NOT_UNIQUELY_LINKED');prepared=prepared[0]
    need(prepared['name']==prepared_prefix(material_payload)+prepared['sha256']+'.json',
        'EVALUATION_INITIAL_PREPARED_NOT_UNIQUELY_LINKED')
    from .trade_evaluation_evidence import utc_epoch
    need(context['fetched_at']<=prepared['value']['observed_at']
        and all(float(utc_epoch(row['captured_at']))<=prepared['value']['observed_at']for row in charts),
        'EVALUATION_INITIAL_PREPARED_TIME_MISMATCH')
    reviews=[row for row in read_reviews(root,material_payload)
        if row['value']['reply_sha256']==response['assistant_sha256']]
    need(len(reviews)==1,'EVALUATION_INITIAL_REVIEW_NOT_UNIQUELY_LINKED');review=reviews[0]
    _initial_review(review['value'],operation,request['request_sha256'],public=public,
        reply_sha=response['assistant_sha256'],received_at=response['received_at'])
    need(review['value']['request']['reply']==response['assistant_text'],
        'EVALUATION_INITIAL_PROVIDER_RECEIPT_MISMATCH')
    cache=PromptCompositionCache.__new__(PromptCompositionCache);cache.root=Path(root)
    prompt=cache.read(material_payload)
    need(prompt is not None,'EVALUATION_INITIAL_RENDERED_PROMPT_MISSING')
    _initial_material(prepared['value'],review['value'],prompt,context_sha=sha(context),
        public=public,observed_at=context['fetched_at'])
    directory=_directory(root)
    try:
        retained=[]
        for row in(prepared,review):
            raw=_private_file(directory,row['name'],1024*1024)
            need(raw==canonical(row['value'])and hashlib.sha256(raw).hexdigest()==row['sha256']
                and len(raw)==row['bytes'],'EVALUATION_INITIAL_RECEIPT_CHANGED')
            retained.append((row['name'],raw))
        prompt_name=cache._name(material_payload);raw_prompt=_private_file(directory,prompt_name,384*1024)
        need(raw_prompt==canonical(prompt),'EVALUATION_INITIAL_RENDERED_PROMPT_MISMATCH')
        need(all(_private_file(directory,name,1024*1024)==raw for name,raw in retained)
            and not _has_followup(root,operation,request['request_sha256']),
            'EVALUATION_NATIVE_RECEIPT_CHANGED_DURING_READ')
        return dict(kind=INITIAL_CUSTODY,operation=operation,request_sha256=request['request_sha256'],
            response_id=response['response_id'],assistant_sha256=response['assistant_sha256'],
            initial_request_record_sha256=digest(request),initial_response_record_sha256=digest(response),
            prepared_material_sha256=prepared['sha256'],native_review_sha256=review['sha256'],
            prompt_cache_sha256=hashlib.sha256(raw_prompt).hexdigest(),context_sha256=digest(context),
            png_evidence_sha256=digest(charts),csv_sha256={r['timeframe']:r['sha256']for r in csv_files},
            **({'chart_attachment_names':png_names} if prepared['value']['schema_version']==2 else {}))
    finally:os.close(directory)


def material_view(turn):
    """Shared material semantics; original initial/follow-up receipts stay unchanged."""
    if type(turn.get('material'))is dict:return turn['material']
    intent=turn['intent']
    return dict(kind='NATIVE_200_CHART_FOLLOWUP',operation=intent.get('operation'),
        request_sha256=intent.get('request_sha256'),marker=intent.get('marker'),
        chart_evidence=intent.get('followup_chart_evidence',[]),attachment_names=intent['followup_attachment_names'],
        prompt_sha256=intent['followup_prompt_sha256'],context_sha256=intent.get('followup_context_sha256'),
        projected_context_sha256=intent.get('projected_context_sha256'),observed_at=intent.get('observed_at'))


def _read_initial_bound_turn(root, manifest):
    from agent.native_chart_followup import _directory, _private_file, pairs, canonical, sha, MAX_BYTES
    from agent.native_analysis_material import KIND, CHART_KIND
    from agent.native_chart_capture import WEBSITE_SIDECAR
    custody=manifest['delivery_custody'];operation=custody['operation'];wire_sha=custody['request_sha256']
    need(not _has_followup(root,operation,wire_sha),'EVALUATION_NATIVE_RECEIPT_CHAIN_INCOMPLETE')
    hashes=('prepared_material_sha256','native_review_sha256','prompt_cache_sha256',
        'initial_request_record_sha256','initial_response_record_sha256')
    need(all(type(custody.get(key))is str and re.fullmatch('[a-f0-9]{64}',custody[key])for key in hashes),
        'EVALUATION_BOUND_MATERIAL_MISMATCH')
    key=sha(dict(operation=operation,request_sha256=wire_sha));parent=_directory(root)
    index=directory=None;retained=[]
    try:
        prepared_name='analysis-prepared-'+key+'-'+custody['prepared_material_sha256']+'.json'
        raw=_private_file(parent,prepared_name,262144);prepared=json.loads(raw,object_pairs_hook=pairs)
        charts_only='chart_attachment_names' in custody
        need(raw==canonical(prepared)and hashlib.sha256(raw).hexdigest()==custody['prepared_material_sha256']
            and type(prepared.get('schema_version')) is int
            and (prepared['schema_version'],prepared.get('kind'))==((2,CHART_KIND) if charts_only else (1,KIND))
            and prepared.get('state')=='PREPARED_NOT_SUBMITTED'and prepared.get('send_attempted')is False
            and prepared.get('operation')==operation and prepared.get('request_sha256')==wire_sha
            and type(prepared.get('material_payload_sha256'))is str
            and re.fullmatch('[a-f0-9]{64}',prepared['material_payload_sha256']),
            'EVALUATION_BOUND_MATERIAL_MISMATCH')
        retained.append((prepared_name,raw))
        prefix='analysis-review-'+key+'-';reviews=[];scanned=0
        for name in os.listdir(parent):
            if not name.startswith(prefix):continue
            need(re.fullmatch(re.escape(prefix)+'[a-f0-9]{64}\\.json',name)is not None,
                'EVALUATION_INITIAL_REVIEW_INVALID')
            scanned+=1;need(scanned<=64,'EVALUATION_INITIAL_REVIEW_INVALID')
            value=_private_file(parent,name,512*1024)
            if hashlib.sha256(value).hexdigest()==custody['native_review_sha256']:
                reviews.append((name,value,json.loads(value,object_pairs_hook=pairs)))
        need(len(reviews)==1,'EVALUATION_INITIAL_REVIEW_NOT_UNIQUELY_LINKED')
        review_name,raw,review=reviews[0]
        need(raw==canonical(review)and review_name==prefix+review.get('request_id','')+'.json',
            'EVALUATION_INITIAL_REVIEW_INVALID');retained.append((review_name,raw))
        prompt_name='mini-prompt-'+prepared['material_payload_sha256']+'.json'
        raw=_private_file(parent,prompt_name,384*1024);prompt=json.loads(raw,object_pairs_hook=pairs)
        need(raw==canonical(prompt)and hashlib.sha256(raw).hexdigest()==custody['prompt_cache_sha256']
            and set(prompt)=={'schema_version','operation','payload_sha256','model_request_id','rendered_prompt','rendered_sha256'}
            and prompt.get('schema_version')==1 and prompt.get('operation')==operation
            and type(prompt.get('rendered_prompt'))is str
            and hashlib.sha256(prompt['rendered_prompt'].encode()).hexdigest()==prompt.get('rendered_sha256'),
            'EVALUATION_INITIAL_RENDERED_PROMPT_MISMATCH');retained.append((prompt_name,raw))
        charts=prepared['chart_evidence'];identity,filename=_index_identity(prepared,charts)
        index=_subdirectory(parent,CAPTURE_INDEX);raw_index=_private_file(index,filename,MAX_BYTES)
        capture=json.loads(raw_index,object_pairs_hook=pairs)
        need(raw_index==canonical(capture)and capture.get('protocol')==CAPTURE_INDEX_PROTOCOL
            and capture.get('identity')==identity and capture.get('native_context_sha256')==prepared['context_sha256']
            and capture.get('sidecar_sha256')==manifest.get('archive_sidecar_sha256'),
            'EVALUATION_ARCHIVE_INDEX_CHANGED')
        paths=[Path(path)for path in capture['paths']]
        need(len(paths)==2 and all(not path.is_absolute()and '..'not in path.parts and path.parts for path in paths)
            and paths[0]!=paths[1]and paths[0].parent==paths[1].parent,'EVALUATION_ARCHIVE_PATH_INVALID')
        directory=os.dup(parent)
        for component in paths[0].parent.parts:
            child=_subdirectory(directory,component);os.close(directory);directory=child
        raw_sidecar=_private_file(directory,WEBSITE_SIDECAR,MAX_BYTES);sidecar=json.loads(raw_sidecar,object_pairs_hook=pairs)
        need(hashlib.sha256(raw_sidecar).hexdigest()==manifest['archive_sidecar_sha256']
            and sidecar.get('native_context_canonical_sha256')==prepared['context_sha256']
            and sidecar.get('marker')==prepared['marker']and sidecar.get('request_sha256')==wire_sha,
            'EVALUATION_ARCHIVE_SIDECAR_MISMATCH')
        public=sidecar['public_market_context']
        _initial_review(review,operation,wire_sha,public=public,reply_sha=custody['assistant_sha256'])
        material=_initial_material(prepared,review,prompt,context_sha=prepared['context_sha256'],
            public=public,observed_at=public['observed_at'])
        files=manifest['files'];csvs=sorted((row for row in files if row['kind']=='CSV'),key=lambda row:row['timeframe'])
        pngs={row['timeframe']:row for row in files if row['kind']=='PNG'}
        names=material['attachment_names']
        need(len(files)==4 and len(csvs)==len(pngs)==2 and set(pngs)=={'15m','1h'}
            and len(names)==len(set(names))==(2 if charts_only else 4)
            and custody['csv_sha256']=={row['timeframe']:row['sha256']for row in csvs}
            and (names==custody['chart_attachment_names'] and prepared['csv_receipts']==[] if charts_only else
                names[2:]==[row['name']for row in csvs] and len(prepared['csv_receipts'])==2
                and all(prepared['csv_receipts'][i]['sha256']==row['sha256']
                    and prepared['csv_receipts'][i]['bytes']==row['bytes']for i,row in enumerate(csvs)))
            and digest(charts)==custody['png_evidence_sha256']
            and all(all(row[field]==pngs[row['timeframe']][field]for field in
                ('source','captured_at','sha256','bytes'))for row in charts)
            and material['observed_at']==manifest['observed_at'], 'EVALUATION_BOUND_MATERIAL_MISMATCH')
        need(all(_private_file(parent,name,1024*1024)==value for name,value in retained)
            and _private_file(index,filename,MAX_BYTES)==raw_index
            and _private_file(directory,WEBSITE_SIDECAR,MAX_BYTES)==raw_sidecar
            and not _has_followup(root,operation,wire_sha), 'EVALUATION_NATIVE_RECEIPT_CHANGED_DURING_READ')
        return dict(material=material,prepared=deepcopy(prepared),review=deepcopy(review),prompt_cache=deepcopy(prompt))
    finally:
        for descriptor in(directory,index,parent):
            if descriptor is not None:os.close(descriptor)


def read_followup_custody(archive_root, operation, request, response, *, context,
                         sidecar, sidecar_sha256, csv_files, png_names):
    """Verify an actual ReceiptStore chain against the final native response.

    All turns in this native implementation complete against the same final
    response. A later incomplete intent therefore keeps the chain uncertain;
    an older completed turn cannot be substituted. Native receipt hashes use
    its ASCII canonical form; the projected evidence uses its own documented
    digest and does not relabel either hash as the other.
    """
    from agent.native_chart_followup import (_directory, _private_file, pairs,
        canonical, sha, MAX_BYTES, validate_material_send_check)
    from agent.native_market_context import convert_native_market_context
    payload = json.loads(request['request_body'], object_pairs_hook=pairs)
    payload['request_sha256'] = request['request_sha256']
    need(payload.get('operation') == operation and
        re.fullmatch(r'[a-f0-9]{64}', request['request_sha256']) is not None,
        'EVALUATION_ARCHIVE_REQUEST_MISMATCH')
    charts = json.loads(response['chart_evidence'], object_pairs_hook=pairs)
    need(type(charts) is list and len(charts) == 2 and
        [r.get('timeframe') for r in charts] == ['15m', '1h'],
        'EVALUATION_HISTORICAL_PNG_REQUIRED')
    need(type(png_names) is list and len(png_names) == 2 and
        len(set(png_names)) == 2 and type(csv_files) is list and len(csv_files) == 2,
        'EVALUATION_HISTORICAL_FOUR_FILES_REQUIRED')
    public = convert_native_market_context(context, now=context['fetched_at'])
    need(sidecar.get('native_context_canonical_sha256') == sha(context) and
        sidecar.get('public_market_context') == public and
        sidecar.get('request_sha256') == request['request_sha256'] and
        sidecar.get('marker') == payload['marker'] and
        re.fullmatch(r'[a-f0-9]{64}', sidecar_sha256) is not None,
        'EVALUATION_ARCHIVE_SIDECAR_MISMATCH')
    expected_names = png_names + [r['name'] for r in csv_files]
    need(len(set(expected_names)) == 4 and
        all(type(n) is str and n not in ('', '.', '..') and
            not any(c in n for c in ('/', '\\', '\x00')) for n in expected_names),
        'EVALUATION_HISTORICAL_FOUR_FILES_REQUIRED')
    key = sha(dict(operation=operation, request_sha256=request['request_sha256']))
    parent = _directory(archive_root)
    directory = None
    try:
        try:
            directory = os.open('dialogue-200-followup',
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        except FileNotFoundError:
            raise ValueError('EVALUATION_NATIVE_FOUR_FILE_RECEIPT_MISSING') from None
        info = os.fstat(directory)
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and
            stat.S_IMODE(info.st_mode) == 0o700, 'EVALUATION_ARCHIVE_NOT_PRIVATE')
        pattern = re.compile(re.escape(key) + r'(?:\.([2-9][0-9]*|1[0-9]+))?\.(intent|complete)\.json')
        names = {}
        for name in os.listdir(directory):
            if not name.startswith(key):
                continue
            match = pattern.fullmatch(name)
            need(match is not None, 'EVALUATION_NATIVE_RECEIPT_CHAIN_INVALID')
            names[(int(match.group(1) or 1), match.group(2))] = name
        need(names, 'EVALUATION_NATIVE_FOUR_FILE_RECEIPT_MISSING')
        count = max(n for n, _ in names)
        need(set(names) == {(n, stage) for n in range(1, count + 1)
            for stage in ('intent', 'complete')}, 'EVALUATION_NATIVE_RECEIPT_CHAIN_INCOMPLETE')
        previous = None
        final_intent = final_complete = None
        retained = []
        required = {'schema_version', 'kind', 'operation', 'request_sha256', 'marker',
            'original_payload_sha256', 'initial_context_sha256', 'followup_context_sha256',
            'projected_context_sha256', 'initial_prompt_sha256', 'followup_prompt_sha256',
            'initial_reply_sha256', 'initial_turns_sha256', 'conversation_url_sha256',
            'initial_chart_evidence', 'initial_attachment_names', 'followup_chart_evidence',
            'followup_attachment_names', 'observed_at', 'closed_candles_per_timeframe',
            'closed_candles_total', 'followup_sequence', 'previous_followup_intent_sha256'}
        for n in range(1, count + 1):
            iraw = _private_file(directory, names[n, 'intent'], MAX_BYTES)
            craw = _private_file(directory, names[n, 'complete'], MAX_BYTES)
            intent = json.loads(iraw, object_pairs_hook=pairs)
            complete = json.loads(craw, object_pairs_hook=pairs)
            need(type(intent) is dict and set(intent) in (required, required | {'material_send_check'})
                and iraw == canonical(intent) and craw == canonical(complete)
                and complete == dict(intent, intent_sha256=sha(intent),
                    response_id=response['response_id'], final_reply_sha256=response['assistant_sha256'])
                and intent['schema_version'] == 1 and intent['kind'] == 'NATIVE_200_CHART_FOLLOWUP'
                and intent['operation'] == operation and intent['request_sha256'] == request['request_sha256']
                and intent['marker'] == payload['marker'] and intent['original_payload_sha256'] == sha(payload)
                and intent['initial_context_sha256'] == sha(payload['context'])
                and intent['followup_sequence'] == n and intent['previous_followup_intent_sha256'] == previous
                and intent['closed_candles_per_timeframe'] == 200 and intent['closed_candles_total'] == 400,
                'EVALUATION_NATIVE_RECEIPT_CHAIN_INVALID')
            if 'material_send_check' in intent:
                validate_material_send_check(intent, now=intent['material_send_check']['send_checked_at'],
                    check_freshness=False)
            retained.extend(((names[n, 'intent'], iraw), (names[n, 'complete'], craw)))
            previous = sha(intent)
            final_intent, final_complete = intent, complete
        need(final_intent['followup_context_sha256'] == sha(context)
            and final_intent['projected_context_sha256'] == sha(public)
            and final_intent['observed_at'] == context['fetched_at']
            and final_intent['followup_chart_evidence'] == charts
            and final_intent['followup_attachment_names'] in (png_names, expected_names),
            'EVALUATION_NATIVE_FOUR_FILE_RECEIPT_MISMATCH')
        # Detect a changed chain while it was read. Unknown or changed bytes
        # are retained as a blocker, never repaired or overwritten here.
        need(set(os.listdir(directory)) >= {name for name, _ in retained}
            and all(_private_file(directory, name, MAX_BYTES) == raw for name, raw in retained)
            and {name for name in os.listdir(directory) if name.startswith(key)} == set(names.values()),
            'EVALUATION_NATIVE_RECEIPT_CHANGED_DURING_READ')
        return dict(operation=operation, request_sha256=request['request_sha256'],
            response_id=response['response_id'], assistant_sha256=response['assistant_sha256'],
            native_intent_sha256=sha(final_intent), native_completion_sha256=sha(final_complete),
            context_sha256=digest(context), png_evidence_sha256=digest(charts),
            csv_sha256={r['timeframe']: hashlib.sha256(r['buffer']).hexdigest() for r in csv_files},
            **({'chart_attachment_names':png_names} if final_intent['followup_attachment_names']==png_names else {}))
    finally:
        if directory is not None:
            os.close(directory)
        os.close(parent)


def read_bound_material_turn(archive_root, material_manifest):
    """Recover the authentic historical user-turn witness for the same room.

    The browser must still verify this exact rendered user prompt, decoded
    images/CSV tiles and final assistant reply against actual loaded room UI.
    Returning the private receipt does not claim that the turn is in that UI.
    The material manifest must originate from the strict closed-trade binder.
    """
    from agent.native_chart_followup import _directory, _private_file, pairs, canonical, sha, MAX_BYTES
    manifest = material_manifest
    need(type(manifest) is dict and type(manifest.get('delivery_custody')) is dict,
        'EVALUATION_BOUND_MATERIAL_REQUIRED')
    custody = manifest['delivery_custody']
    operation, request_sha = custody.get('operation'), custody.get('request_sha256')
    need(type(operation) is str and type(request_sha) is str and
        re.fullmatch(r'[a-f0-9]{64}', request_sha) is not None and
        custody.get('context_sha256') == manifest.get('context_sha256'),
        'EVALUATION_BOUND_MATERIAL_MISMATCH')
    if custody.get('kind')==INITIAL_CUSTODY:
        return _read_initial_bound_turn(archive_root,manifest)
    key = sha(dict(operation=operation, request_sha256=request_sha))
    parent = _directory(archive_root)
    directory = index = None
    try:
        try:
            directory = _subdirectory(parent, 'dialogue-200-followup')
        except FileNotFoundError:
            raise ValueError('EVALUATION_NATIVE_FOUR_FILE_RECEIPT_MISSING') from None
        pattern = re.compile(re.escape(key) + r'(?:\.([2-9][0-9]*|1[0-9]+))?\.(intent|complete)\.json')
        names = {}
        for name in os.listdir(directory):
            if not name.startswith(key):
                continue
            found = pattern.fullmatch(name)
            need(found is not None, 'EVALUATION_NATIVE_RECEIPT_CHAIN_INVALID')
            names[int(found.group(1) or 1), found.group(2)] = name
        need(names, 'EVALUATION_NATIVE_FOUR_FILE_RECEIPT_MISSING')
        count = max(n for n, _ in names)
        need(set(names) == {(n, stage) for n in range(1, count + 1)
            for stage in ('intent', 'complete')}, 'EVALUATION_NATIVE_RECEIPT_CHAIN_INCOMPLETE')
        previous = None
        retained = []
        for n in range(1, count + 1):
            iraw = _private_file(directory, names[n, 'intent'], MAX_BYTES)
            craw = _private_file(directory, names[n, 'complete'], MAX_BYTES)
            intent = json.loads(iraw, object_pairs_hook=pairs)
            complete = json.loads(craw, object_pairs_hook=pairs)
            need(iraw == canonical(intent) and craw == canonical(complete) and
                complete == dict(intent, intent_sha256=sha(intent),
                    response_id=custody['response_id'], final_reply_sha256=custody['assistant_sha256']) and
                intent.get('schema_version') == 1 and intent.get('kind') == 'NATIVE_200_CHART_FOLLOWUP' and
                intent.get('operation') == operation and intent.get('request_sha256') == request_sha and
                intent.get('followup_sequence') == n and
                intent.get('previous_followup_intent_sha256') == previous,
                'EVALUATION_NATIVE_RECEIPT_CHAIN_INVALID')
            retained.extend(((names[n, 'intent'], iraw), (names[n, 'complete'], craw)))
            previous = sha(intent)
        need(sha(intent) == custody.get('native_intent_sha256') and
            sha(complete) == custody.get('native_completion_sha256') and
            digest(intent.get('followup_chart_evidence')) == custody.get('png_evidence_sha256') and
            intent.get('observed_at') == manifest.get('observed_at'),
            'EVALUATION_BOUND_MATERIAL_MISMATCH')
        files = manifest.get('files')
        need(type(files) is list and len(files) == 4, 'EVALUATION_HISTORICAL_FOUR_FILES_REQUIRED')
        csvs = sorted((r for r in files if r.get('kind') == 'CSV'), key=lambda r: r['timeframe'])
        pngs = {r['timeframe']: r for r in files if r.get('kind') == 'PNG'}
        names_sent = intent.get('followup_attachment_names')
        charts_only = 'chart_attachment_names' in custody
        need(type(names_sent) is list and len(names_sent) == len(set(names_sent)) == (2 if charts_only else 4) and
            len(csvs) == 2 and {r['timeframe'] for r in csvs} == {'15m', '1h'} and
            (names_sent == custody['chart_attachment_names'] if charts_only else
             names_sent[2:] == [r['name'] for r in csvs]) and
            custody.get('csv_sha256') == {r['timeframe']: r['sha256'] for r in csvs} and
            set(pngs) == {'15m', '1h'} and all(
                all(row[k] == pngs[row['timeframe']][k] for k in ('source', 'captured_at', 'sha256', 'bytes'))
                for row in intent['followup_chart_evidence']), 'EVALUATION_BOUND_MATERIAL_MISMATCH')
        identity, filename = _index_identity(intent, intent['followup_chart_evidence'])
        try:
            index = _subdirectory(parent, CAPTURE_INDEX)
            raw_index = _private_file(index, filename, MAX_BYTES)
        except FileNotFoundError:
            raise ValueError('EVALUATION_OWNED_CAPTURE_NOT_INDEXED') from None
        capture = json.loads(raw_index, object_pairs_hook=pairs)
        need(raw_index == canonical(capture) and capture.get('protocol') == CAPTURE_INDEX_PROTOCOL and
            capture.get('identity') == identity and
            capture.get('native_context_sha256') == intent.get('followup_context_sha256') and
            capture.get('sidecar_sha256') == manifest.get('archive_sidecar_sha256'),
            'EVALUATION_ARCHIVE_INDEX_CHANGED')
        need(all(_private_file(directory, name, MAX_BYTES) == raw for name, raw in retained) and
            {name for name in os.listdir(directory) if name.startswith(key)} == set(names.values()),
            'EVALUATION_NATIVE_RECEIPT_CHANGED_DURING_READ')
        return dict(intent=deepcopy(intent), completion=deepcopy(complete))
    finally:
        for fd in (index, directory, parent):
            if fd is not None:
                os.close(fd)


def read_bound_material_files(archive_root, material_manifest, *, charts):
    """Read the original four files for a historical evaluation in another room.

    Existing receipt/index custody remains authoritative. CSVs are rebuilt
    byte-for-byte from the archived public observation at its recorded clock;
    no fresh market data or current-time freshness exception is introduced.
    The returned PNG evidence omits old upload IDs: a later delivery must prove
    its own actual attachments and response through the native receipt path.
    """
    from agent.native_chart_followup import _directory, _private_file, pairs, canonical, sha, MAX_BYTES
    from agent.native_chart_capture import WEBSITE_SIDECAR, website_rgb
    from agent.native_data_files import prepare_data_files
    from agent.binance_website_chart import SOURCE, CONTRACT, VIEWPORT, PERIODS, url_for
    from .trade_evaluation_evidence import utc_epoch
    need(type(charts.MAX_PNG) is int and 1024 <= charts.MAX_PNG <= 16 * 1024 * 1024
        and callable(charts.png_pixels), 'EVALUATION_NATIVE_PNG_READER_REQUIRED')
    manifest = material_manifest
    turn = read_bound_material_turn(archive_root, manifest)
    intent = material_view(turn)
    core = [{k: r[k] for k in _PNG_FIELDS} for r in intent['chart_evidence']]
    identity, filename = _index_identity(intent, core)
    root = Path(archive_root)
    parent = _directory(root)
    index = directory = None
    try:
        index = _subdirectory(parent, CAPTURE_INDEX)
        raw_index = _private_file(index, filename, MAX_BYTES)
        capture = json.loads(raw_index, object_pairs_hook=pairs)
        need(raw_index == canonical(capture) and capture.get('protocol') == CAPTURE_INDEX_PROTOCOL
            and capture.get('identity') == identity
            and capture.get('native_context_sha256') == intent['context_sha256']
            and capture.get('sidecar_sha256') == manifest['archive_sidecar_sha256']
            and type(capture.get('paths')) is list and len(capture['paths']) == 2,
            'EVALUATION_ARCHIVE_INDEX_CHANGED')
        relative = [Path(p) for p in capture['paths']]
        need(all(not p.is_absolute() and '..' not in p.parts and p.parts for p in relative)
            and relative[0] != relative[1] and relative[0].parent == relative[1].parent,
            'EVALUATION_ARCHIVE_PATH_INVALID')
        directory = os.dup(parent)
        for component in relative[0].parent.parts:
            child = _subdirectory(directory, component)
            os.close(directory)
            directory = child
        raw_sidecar = _private_file(directory, WEBSITE_SIDECAR, MAX_BYTES)
        sidecar = json.loads(raw_sidecar, object_pairs_hook=pairs)
        need(hashlib.sha256(raw_sidecar).hexdigest() == capture['sidecar_sha256']
            and sidecar.get('schema_version') == 2 and sidecar.get('source') == SOURCE
            and sidecar.get('ui_contract') == CONTRACT and sidecar.get('marker') == intent['marker']
            and sidecar.get('request_sha256') == intent['request_sha256']
            and sidecar.get('native_context_canonical_sha256') == capture['native_context_sha256']
            and sidecar.get('native_context_hash_encoding') == 'JSON_SORTED_COMPACT_ASCII_V1'
            and sidecar.get('legacy_evidence') == core
            and sidecar.get('network_navigation_performed') is True
            and sidecar.get('persistent_browser_context_used') is False
            and type(sidecar.get('charts')) is dict and set(sidecar['charts']) == {'15m', '1h'},
            'EVALUATION_ARCHIVE_SIDECAR_MISMATCH')
        public = sidecar['public_market_context']
        need(type(public) is dict and public.get('observed_at') == manifest['observed_at']
            and public['observed_at'] == intent['observed_at']
            and sha(public) == intent['projected_context_sha256'],
            'EVALUATION_HISTORICAL_CONTEXT_MISMATCH')
        # The same 400-closed validator and deterministic CSV formatter used
        # for the original native delivery; the running bar stays separate.
        csvs = prepare_data_files(public, now=public['observed_at'])
        files = {(r['kind'], r['timeframe']): r for r in manifest['files']}
        need(set(files) == {(kind, tf) for kind in ('PNG', 'CSV') for tf in ('15m', '1h')},
            'EVALUATION_HISTORICAL_FOUR_FILES_REQUIRED')
        for row in csvs:
            saved = files['CSV', row['timeframe']]
            need(row['name'] == saved['name'] and row['sha256'] == saved['sha256']
                and row['sha256'] == manifest['delivery_custody']['csv_sha256'][row['timeframe']]
                and len(row['buffer']) == saved['bytes'] and row['closed_count'] == saved['closed_count'] == 200,
                'EVALUATION_HISTORICAL_CSV_MISMATCH')
        if 'chart_attachment_names' not in manifest['delivery_custody']:
            need(intent['attachment_names'][2:] == [r['name'] for r in csvs],
                'EVALUATION_HISTORICAL_CSV_MISMATCH')
        pngs = []
        latest_capture = max(utc_epoch(r['captured_at']) for r in core)
        for tf, path, receipt, submitted_name in zip(('15m', '1h'), relative, core,
                intent['attachment_names'][:2]):
            saved = files['PNG', tf]
            captured = utc_epoch(receipt['captured_at'])
            need(receipt['source'] == SOURCE and receipt['symbol'] == public['symbol']
                and receipt['timeframe'] == tf and path.name == saved['name']
                and all(receipt[k] == saved[k] for k in ('source', 'captured_at', 'sha256', 'bytes'))
                and public['observed_at'] <= captured <= latest_capture
                and latest_capture - captured <= 180,
                'EVALUATION_HISTORICAL_PNG_MISMATCH')
            raw = _private_file(directory, path.name, charts.MAX_PNG)
            need(len(raw) == receipt['bytes'] and hashlib.sha256(raw).hexdigest() == receipt['sha256'],
                'EVALUATION_HISTORICAL_PNG_MISMATCH')
            row = sidecar['charts'][tf]
            clip = row.get('capture_clip')
            need(type(clip) is dict and set(clip) == {'x', 'y', 'width', 'height'}
                and clip['x'] == clip['y'] == 0 and all(type(clip[k]) is int for k in clip)
                and 700 <= clip['width'] <= VIEWPORT['width']
                and 400 <= clip['height'] <= VIEWPORT['height'],
                'EVALUATION_HISTORICAL_WEBSITE_SCREENSHOT_INVALID')
            pixels = website_rgb({'png_pixels': charts.png_pixels}, raw, charts.MAX_PNG,
                dimensions=(clip['width'], clip['height']))
            need(row.get('source') == SOURCE and row.get('ui_contract') == CONTRACT
                and row.get('page_url') == url_for(public['symbol']) and row.get('symbol') == public['symbol']
                and row.get('market') == 'USDT_PERPETUAL' and row.get('timeframe') == tf
                and row.get('captured_at') == receipt['captured_at']
                and row.get('capture_observed_at') == float(captured) and row.get('viewport') == VIEWPORT
                and row.get('observed_bar_interval_ms') == PERIODS[tf]
                and row.get('screenshot_png_sha256') == receipt['sha256']
                and row.get('screenshot_rgb_sha256') == hashlib.sha256(pixels).hexdigest()
                and row.get('exchange_website_screenshot') is True
                and row.get('browser_screenshot_of_data_render') is False,
                'EVALUATION_HISTORICAL_WEBSITE_SCREENSHOT_INVALID')
            visible = row.get('visible_range')
            need(type(visible) is dict and visible.get('verification') == 'VISIBLE_CANDLE_HOVER_ENDPOINTS_UTC_V1',
                'EVALUATION_HISTORICAL_WEBSITE_SCREENSHOT_INVALID')
            first, last = visible.get('first_visible_open_time_ms'), visible.get('last_visible_open_time_ms')
            period = PERIODS[tf]
            closed = public['candles'][tf]
            need(type(first) is int and type(last) is int and first % period == last % period == 0
                and first <= closed[0]['open_time'] - 2 * period and last >= closed[-1]['open_time']
                and last <= public.get('collection_finished_server_time_ms', public['server_time_ms']) // period * period
                and visible.get('required_closed_count') == 200
                and visible.get('required_first_open_time_ms') == closed[0]['open_time']
                and visible.get('required_last_close_time_ms') == closed[-1]['close_time']
                and visible.get('running_candle_in_closed_count') is False
                and visible.get('covered_closed_count') ==
                    (min(last, public['server_time_ms'] // period * period - period) - first) // period + 1,
                'EVALUATION_HISTORICAL_WEBSITE_SCREENSHOT_INVALID')
            need(submitted_name == intent['marker'] + '-' + tf + '-' + receipt['sha256'][:12] + '.png',
                'EVALUATION_NATIVE_ARTIFACT_MISMATCH')
            pngs.append(dict(kind='PNG', name=submitted_name, path=str(root / path), mimeType='image/png',
                buffer=raw, **receipt))
        # Retain the actual receipts, index and sidecar: changed/unknown
        # custody during the read is a blocker, never a replay opportunity.
        need(_private_file(index, filename, MAX_BYTES) == raw_index
            and _private_file(directory, WEBSITE_SIDECAR, MAX_BYTES) == raw_sidecar
            and read_bound_material_turn(root, manifest) == turn,
            'EVALUATION_ARCHIVE_CHANGED_DURING_READ')
        return dict(symbol=public['symbol'], paths=[p['path'] for p in pngs], pngs=pngs, csvs=csvs,
            chart_evidence=deepcopy(core), observed_at=public['observed_at'],
            captured_at={r['timeframe']: r['captured_at'] for r in core}, turn=turn)
    finally:
        for fd in (directory, index, parent):
            if fd is not None:
                os.close(fd)


class NativeHistoricalArchiveReader:
    """Native namespace adapter; no guessed path or filesystem-wide lookup.

    ``capture_lookup`` is an internal actor-owned receipt/index lookup, not
    Office input. The default uses only the index produced by the native
    capture wrapper. Legacy captures without that index remain unbound.
    """
    def __init__(self, charts, archive_root, *, image_artifacts=None, capture_lookup=None):
        need(capture_lookup is None or callable(capture_lookup), 'EVALUATION_OWNED_CAPTURE_LOOKUP_REQUIRED')
        need(image_artifacts is None or callable(image_artifacts), 'EVALUATION_NATIVE_ARTIFACT_READER_REQUIRED')
        self.charts, self.root = charts, Path(archive_root)
        self.lookup = capture_lookup or (lambda op, req, res: lookup_capture_paths(self.root, op, req, res))
        self.image_artifacts = image_artifacts

    def __call__(self, operation, request, response):
        from agent.native_chart_followup import _directory, _private_file, pairs, MAX_BYTES
        from agent.native_chart_capture import WEBSITE_SIDECAR
        paths = self.lookup(operation, deepcopy(request), deepcopy(response))
        need(type(paths) is list and len(paths) == 2, 'EVALUATION_OWNED_CAPTURE_NOT_FOUND')
        selected = [Path(p) for p in paths]
        need(all(p.is_absolute() and '..' not in p.parts and self.root in p.parents for p in selected)
            and selected[0] != selected[1] and selected[0].parent == selected[1].parent,
            'EVALUATION_ARCHIVE_PATH_INVALID')
        directory = _directory(self.root)
        try:
            for component in selected[0].parent.relative_to(self.root).parts:
                child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                os.close(directory)
                directory = child
                info = os.fstat(directory)
                need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and
                    stat.S_IMODE(info.st_mode) == 0o700, 'EVALUATION_ARCHIVE_NOT_PRIVATE')
            raw_sidecar = _private_file(directory, WEBSITE_SIDECAR, MAX_BYTES)
            sidecar = json.loads(raw_sidecar, object_pairs_hook=pairs)
        finally:
            os.close(directory)
        payload = json.loads(request['request_body'], object_pairs_hook=pairs)
        context = _context(sidecar, payload)
        charts = json.loads(response['chart_evidence'], object_pairs_hook=pairs)
        core_charts = [{k: row[k] for k in _PNG_FIELDS} for row in charts]
        # Native DOM.ask/_upload names the submitted PNGs from immutable
        # marker/timeframe/hash, independently of random archive basenames.
        # Historical readers never call the LIVE image_artifacts freshness
        # gate or change its clock. project_native_archive below revalidates
        # actual bytes/pixels/private sidecar at the ORIGINAL capture instant.
        png_names=[payload['marker']+'-'+row['timeframe']+'-'+row['sha256'][:12]+'.png'
            for row in core_charts]
        if self.image_artifacts is not None:
            artifacts=self.image_artifacts(paths,core_charts)
            need(type(artifacts) is list and len(artifacts)==2 and
                all(type(a) in (tuple,list) and len(a)==3 and type(a[1]) is bytes
                    and a[2]==c and hashlib.sha256(a[1]).hexdigest()==c['sha256']
                    and len(a[1])==c['bytes'] for a,c in zip(artifacts,core_charts)),
                'EVALUATION_NATIVE_ARTIFACT_MISMATCH')
        def delivery(op, req, res, sidecar_sha, csvs):
            need(sidecar_sha == hashlib.sha256(raw_sidecar).hexdigest(),
                'EVALUATION_ARCHIVE_CHANGED_DURING_READ')
            if _has_followup(self.root,op,req['request_sha256']):
                return read_followup_custody(self.root, op, req, res, context=context, sidecar=sidecar,
                    sidecar_sha256=sidecar_sha, csv_files=csvs, png_names=png_names)
            return read_initial_custody(self.root,op,req,res,context=context,sidecar=sidecar,
                csv_files=csvs,png_names=png_names)
        return project_native_archive(self.charts, self.root, request, response,
            paths=paths, delivery_reader=delivery)
