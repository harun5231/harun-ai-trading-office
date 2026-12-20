"""Reproduce retained Mini with the reviewed UTC fix and HTTP diagnostics.

This prepares an image input, never a provider request or production deployment.
The canonical service retains historical Hermes compatibility for audit/tests;
the restored Mini image contains no Hermes runtime or bridge imports.
"""
import ast
import base64
import hashlib
import json
from pathlib import Path
import zlib


ROOT = Path(__file__).resolve().parents[1]
PROFILE = 'RESTORED_MINI_CONTEXT_PRIVACY_V6'
BASE_IMAGE = 'ghcr.io/harun5231/harun-neurobro-agent@sha256:83e5d17b04bfe2b577d9e401859a5e1221eeb564f7e5d776391b757909fa4626'
BASE_COMMIT = '4a0e65910ac4c36a73c7dcf99b566edbdd02f16a'
BASE_SHA256 = '4700ad77d5e7d05857d3eb1bc8f14c5d3cb3731e36fbbec80025a378b9c42ca7'
UTC_PATCH = 'b06fdf08abee9feeedc686f5ef5b25aa717ea03f'
UTC_SOURCE_SHA256 = '8ff6f3d25a4dc72c644b101205620196b4f6c202b0e32af947fbd1cc948fbcde'
V5_SOURCE_SHA256 = 'de20014917614a913b24a61b13ad1dcdb2eac6b74d92806d972f5c31c10c86aa'
TERRA_V3_MODEL_SHA256 = '3ee5526790acc13a8ebf6129bf4476921a48b9b27a1a4727ba938148948135ab'
TERRA_V3_SERVICE_SHA256 = '472714228ad9382311bd1e746a65c7ff6c4c3f5e6d3459d74a006a45d0113df7'
TERRA_V4_SERVICE_SHA256 = '066700c28e2943bb638dfc57f4697c7ec444b65ebd45fdce716ded501d58b041'
TERRA_V4_MODEL_SHA256 = '078c133ab8c52d2895df394ded87ad85049b882bdf85c77eabf8b620e3272d7b'
TERRA_V5_SERVICE_SHA256 = '360a4b56f66e35b4a209248ff1de1e7d20a60e8c3b5567bd499a23a4c294d2ec'
TERRA_V5_MODEL_SHA256 = '8341efe15150bfe3bfcb3874998adcacb38711f5fa1632b75e204e17c64d83af'
TERRA_V6_SERVICE_SHA256 = '0d92372707953ac4782c623ec6430f4182ee93a3e3738e1b695ca1ad52f4831f'
TERRA_V6_MODEL_SHA256 = '2eeb1dbe73beacad96ba921145248fcd245e66e42912b18aa74a407915f6282c'
TERRA_V8_SERVICE_SHA256 = '27fc0bed2405ea76227c1d46eeb2fa8cc2c0a0c9567a3f829d623bba75b9086f'
TERRA_V8_MODEL_SHA256 = '8c12e8310d9208873418edb9f55f8d297e76ecccf3be834c6e27da97c76da5dd'
SOURCE_SHA256 = 'edb8bdd71a801d3d6b9d03cbbf8b1cfc5b1f9253ede36480b05394af0f8ee6f3'
CANONICAL_SERVICE_SHA256 = 'eda83e357f8d8d0f0c7f77b51347ead3e1a39d4e09062fb84d9cac5f034e8eb2'
PROMPT_SOURCE_SHA256 = '530b47fcead2e77211634be7bad28b54fb1d1e384decdd3171d5cf345e940bd3'
GENERATED = Path('deploy/.mini-dialogue-runtime/agent/dialogue_service.py')
GENERATED_LLM = Path('deploy/.mini-dialogue-runtime/agent/llm.py')
GENERATED_STATUS = Path('deploy/.mini-dialogue-runtime/agent/native_status_bridge.py')
GENERATED_PROMPT = Path('deploy/.mini-dialogue-runtime/agent/native_prompt_composition.py')
MODEL_SOURCE_SHA256 = '9f9af3ab415015587540793dcc1f6a5307ccdee7f92d40f182e497f85d67d02a'
# Preserve the source-verified V5 preimage; apply new grammar only after V6 derivation.
V5_DISCUSSION_SOURCE = 'def _without_discussion_structure(question):\n    """Ignore proven list labels and explicit RR notation, never price levels."""\n    blocks=re.split(r\'(\\n[ \\t]*\\n)\',question)\n    for index in range(0,len(blocks),2):\n        block=blocks[index]\n        labels=list(re.finditer(r\'(?m)(^|[,;:\\n])[ \\t]*([1-9]\\d?)\\)[ \\t]+(?=[^\\W\\d_])\',block))\n        if len(labels)<2 or [int(item.group(2)) for item in labels]!=list(range(1,len(labels)+1)):\n            continue\n        first=labels[0];intro=block[:first.start()]\n        introduced=(first.start()==0 or first.group(1)==\':\'\n            and re.search(r\'\\b(?:output|jawaban|ringkasan|format|poin|langkah|syarat|kriteria|evaluasi|rincian)\\b\',intro,re.I)\n            and not re.search(r\'\\b(?:ENTRY|SL|TP|harga|price)\\s*$\',intro,re.I))\n        if introduced:\n            for item in reversed(labels):\n                start,end=item.span(2);block=block[:start]+block[end:]\n            blocks[index]=block\n    question=\'\'.join(blocks)\n    ratio=r\'1\\s*:\\s*[1-9]\\d{0,2}(?!\\d|[.,]\\d)\'\n    series=ratio+r\'(?:\\s*/\\s*\'+ratio+r\')*\'\n    question=re.sub(r\'(?i)(\\b(?:RISK\\s*REWARD|R\\s*:\\s*R|RR)\\s*\'\n        r\'(?:(?:minimal|minimum|target|sebesar|adalah)\\s*)?)(\'+series+r\')\',r\'\\1\',question)\n    question=re.sub(r\'(?i)(\\b(?:rekomendasi\\s+)?TP\\s*\\(\\s*\'\n        r\'(?:boleh|RR|R\\s*:\\s*R|RISK\\s*REWARD)\\s+)(\'+series+r\')(\\s*\\))\',r\'\\1\\3\',question)\n    return question'
V5_DISCUSSION_SHA256 = 'bc9c9b2ca6921eef2bd7f99244fe72b9858943f2eb4c5c6899eb2f69bfb7c7fa'
UNCHANGED_SOURCES = {
    'agent/memory.py': '0fc28cf527a27e653cd9992946afbbba14bb2ed276833c06d1f9e88634dfb272',
    'agent/dialogue_client.py': '4b8bd10400fd5d6737eddcd66427e2f75c7481533af66b30d9b2d6a5bed76f7d',
    'agent/native_status_bridge.py': '5af993e8e6400e0263cc4566b7d8d02ffa52169938501e18b76ae8a526f701ae',
}


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def build_utc_source(root=ROOT):
    root = Path(root)
    encoded = b''.join((root / 'deploy/mini-dialogue-service-4a0e659.zlib.b85').read_bytes().splitlines())
    raw = zlib.decompress(base64.b85decode(encoded))
    if sha256(raw) != BASE_SHA256:
        raise ValueError('MINI_RETAINED_SOURCE_CHANGED')
    for name, expected in UNCHANGED_SOURCES.items():
        if sha256((root / name).read_bytes()) != expected:
            raise ValueError('MINI_RETAINED_DEPENDENCY_CHANGED')
    source = raw.decode('utf-8')
    current = (root / 'agent/dialogue_service.py').read_text()
    nodes = [node for node in ast.parse(current).body
        if isinstance(node, ast.FunctionDef) and node.name == '_without_sourced_utc_times']
    if len(nodes) != 1:
        raise ValueError('MINI_UTC_SOURCE_UNVERIFIED')
    helper = ast.get_source_segment(current, nodes[0])
    needle = r"    without_timeframes = re.sub(r'(?i)\b(?:15\s*M|1\s*H|2\s*R|1\s*:\s*2)\b', '', question)"
    if source.count(needle) != 1 or source.count('def validate_question_sources(') != 1:
        raise ValueError('MINI_UTC_PATCH_TARGET_CHANGED')
    source = source.replace('def validate_question_sources(',
        helper + '\n\n\ndef validate_question_sources(', 1).replace(needle,
        r"    without_timeframes = re.sub(r'(?i)\b(?:15\s*M|1\s*H|2\s*R|1\s*:\s*2)\b', ''," +
        '\n        _without_sourced_utc_times(question,request))', 1)
    result = source.encode('utf-8')
    if sha256(result) != UTC_SOURCE_SHA256:
        raise ValueError('MINI_DERIVED_SOURCE_CHANGED')
    tree = ast.parse(source)
    if any(isinstance(node, ast.ImportFrom) and 'hermes' in (node.module or '')
           for node in tree.body):
        raise ValueError('MINI_HERMES_IMPORT_REFUSED')
    compile(source, 'retained-mini-dialogue-service.py', 'exec')
    return result


PURPOSE_RECEIPT = '''    def _existing_purpose_receipt(self, request):
        """Read exact historical receipts without funding a forbidden purpose."""
        operation = 'delegated-model:' + request['request_id']
        memo = ({key:value for key,value in request.items() if key != 'deadline_epoch'}
            if request['phase'].startswith('COMPOSE_') else request)
        with self.memory.lock:
            row = self.memory.db.execute('SELECT kind,request_hash,state,result FROM operations '
                'WHERE operation_id=?',(operation,)).fetchone()
        if row is not None:
            if row[2] in ('STARTED','UNKNOWN'):
                raise DialogueError('DIALOGUE_OPERATION_UNKNOWN')
            if (row[0] == 'DELEGATED_MODEL_DIALOGUE' and row[1] == hashlib.sha256(canonical(memo).encode()).hexdigest()
                    and row[2] == 'DONE' and type(row[3]) is str):
                result = decode_json(row[3].encode())
                if type(result) is dict and '_agent_not_sent' not in result:
                    return validate_result(result,request)
        try:
            denial = {'schema_version':1,'authority':'MODEL_PURPOSE_POLICY','operation_id':operation,
                'phase':request['phase'],'reason':'DIALOGUE_MODEL_PURPOSE_NOT_ALLOWED',
                'request_sent':False,'provider_response_received':False}
            key = 'dialogue-model-purpose-denied:'+hashlib.sha256(canonical(denial).encode()).hexdigest()
            if self.memory.get(key) is None:
                self.memory.put(key,{**denial,'observed_at':self.clock()})
        except Exception:
            pass
        raise NotSent('DIALOGUE_MODEL_PURPOSE_NOT_ALLOWED')

'''


def apply_purpose_policy(raw,root=ROOT):
    source=raw.decode()
    current=(Path(root)/'agent/dialogue_service.py').read_text()
    helpers=[node for node in ast.parse(current).body if isinstance(node,ast.FunctionDef)
        and node.name == '_archive_compose_request']
    if len(helpers)!=1 or sha256(V5_DISCUSSION_SOURCE.encode())!=V5_DISCUSSION_SHA256:
        raise ValueError('MINI_DISCUSSION_STRUCTURE_SOURCE_UNVERIFIED')
    # Reconstruct the pinned V5 preimage before projecting the new archive guard.
    archive=ast.get_source_segment(current,helpers[0])
    archive=archive.replace(
        "        need(OpenAIDialogue.quota_archive_matches(memory,'delegated-model:'+original['request_id'],\n"
        "                operation_id,original['phase'],request_hash),'DIALOGUE_OPERATION_ID_MISMATCH')\n",'',1)
    archive=archive.replace('        memo={key:value',
        "        need(operation_id=='delegated-model:'+original['request_id'],'DIALOGUE_OPERATION_ID_MISMATCH')\n"
        "        memo={key:value",1)
    helper='\n\n\n'.join([archive,V5_DISCUSSION_SOURCE])
    source=source.replace('def validate_question_sources(',helper+'\n\n\ndef validate_question_sources(',1)
    source=source.replace('_without_sourced_utc_times(question,request))',
        '_without_discussion_structure(_without_sourced_utc_times(question,request)))',1)
    source=source.replace('from .memory import Memory, canonical',
        'from .llm import PAID_DIALOGUE_PHASES\nfrom .memory import Memory, canonical',1)
    source=source.replace('    def process(self, request):',PURPOSE_RECEIPT+'    def process(self, request):',1)
    needle='        request = validate_request(request, now=self.clock())\n        with self.lock:'
    if source.count(needle)!=1:
        raise ValueError('MINI_PURPOSE_PATCH_TARGET_CHANGED')
    source=source.replace(needle,'        request = validate_request(request, now=self.clock())\n'
        '        if request[\'phase\'] not in PAID_DIALOGUE_PHASES:\n'
        '            with self.lock:\n'
        '                return self._existing_purpose_receipt(request)\n        with self.lock:',1)
    source=source.replace('                    return original_transport(payload)',
        "                    _archive_compose_request(self.memory,current_id,request,self.clock())\n"
        "                    validate_request(request,now=self.clock())\n"
        "                    need(not self.stopping.is_set() and self.configuration_ready(),'DIALOGUE_UNAVAILABLE')\n"
        "                    need(time.monotonic()<until,'DIALOGUE_DEADLINE_EXPIRED')\n"
        "                    self.model.bind_operation(current_id,request['phase'])\n"
        '                    return original_transport(payload)',1)
    source=source.replace("                    decision = self.model.plan(history, request['reply'], **arguments)",
        "                    self.model.bind_operation(current_id,request['phase'])\n"
        "                    decision = self.model.plan(history, request['reply'], **arguments)",1)
    source=source.replace('def safe_error(error):\n',
        "def safe_error(error):\n    if isinstance(error,NotSent) and str(error)=='DIALOGUE_MODEL_PURPOSE_NOT_ALLOWED':\n"
        "        return 'DIALOGUE_MODEL_NOT_SENT'\n",1)
    initial=('            def execute():\n'
        '                validate_request(request, now=self.clock())\n'
        "                remaining = min(45.0, request['deadline_epoch'] - self.clock())\n"
        "                need(remaining > 0, 'DIALOGUE_DEADLINE_EXPIRED')\n")
    if source.count(initial)!=1:
        raise ValueError('MINI_PRE_PROVIDER_INITIAL_GATE_CHANGED')
    source=source.replace(initial,'            def execute():\n                try:\n'+
        ''.join('    '+line+'\n' for line in initial.splitlines()[1:])+
        '                except DialogueError as error:\n                    raise NotSent(str(error)) from None\n',1)
    marker='                # Last possible gate check immediately before provider dispatch.\n'
    source=source.replace(marker+'                validate_request(request, now=self.clock())\n',
        marker+'                try:\n                    validate_request(request, now=self.clock())\n'
        '                except DialogueError as error:\n                    raise NotSent(str(error)) from None\n',1)
    start=source.index('                def gated_transport(payload):\n')
    body_start=start+len('                def gated_transport(payload):\n')
    end=source.index('                    return original_transport(payload)\n',body_start)
    # The original provider call deliberately remains OUTSIDE this catch. Its
    # timeout/transport/response failures must retain UNKNOWN semantics.
    source=(source[:body_start]+'                    try:\n'+''.join(
        '    '+line+'\n' for line in source[body_start:end].splitlines())+
        '                    except DialogueError as error:\n                        raise NotSent(str(error)) from None\n'+source[end:])
    return source.encode()


def build_v5_source(root=ROOT):
    raw=apply_purpose_policy(build_utc_source(root),root)
    if sha256(raw)!=V5_SOURCE_SHA256:
        raise ValueError('MINI_PURPOSE_SOURCE_CHANGED')
    return raw


def apply_reviewed_analysis_guards(source, reviewed):
    names = ('_number_values', '_without_discussion_structure', 'prepare_analysis_decision')
    changes = {node.name: ast.get_source_segment(reviewed, node) for node in ast.parse(reviewed).body
               if isinstance(node, ast.FunctionDef) and node.name in names}
    if set(changes) != set(names):
        raise ValueError('MINI_ANALYSIS_GUARDS_UNVERIFIED')
    for name in names[:2]:
        nodes = [node for node in ast.parse(source).body
                 if isinstance(node, ast.FunctionDef) and node.name == name]
        if len(nodes) != 1:
            raise ValueError('MINI_ANALYSIS_GUARD_PREIMAGE_UNVERIFIED')
        source = source.replace(ast.get_source_segment(source, nodes[0]), changes[name], 1)
    insert = 'def validate_result(value, request):'
    execute = "                value = validate_decision({'action':decision.action,"
    if source.count(insert) != 1 or source.count(execute) != 1:
        raise ValueError('MINI_ANALYSIS_GUARD_CALLER_UNVERIFIED')
    source = source.replace(insert, changes['prepare_analysis_decision'] + '\n\n\n' + insert, 1)
    return source.replace(execute, execute.replace('validate_decision', 'prepare_analysis_decision'), 1)


# Restrict the extra identities to stored responses. The active model comes
# exclusively from OpenAIDialogue.model in the hash-pinned client.
CHART_RECEIPT = "api.get('model') in (OpenAIDialogue.model,'gpt-5-mini')"
MINI_RECEIPT = "api.get('model') in (OpenAIDialogue.model,'gpt-5-mini','gpt-6.1-terra')"


def _chart_receipt_preimage(method):
    if method.count(MINI_RECEIPT) != 1:
        raise ValueError('MINI_RECEIPT_SCOPE_CHANGED')
    return method.replace(MINI_RECEIPT, CHART_RECEIPT, 1)


def apply_context_privacy_policy(raw,root=ROOT):
    if sha256(raw)!=V5_SOURCE_SHA256:
        raise ValueError('MINI_V6_PARENT_CHANGED')
    current=(Path(root)/'agent/dialogue_service.py').read_text()
    if sha256(current.encode())!=CANONICAL_SERVICE_SHA256:
        raise ValueError('MINI_V6_REVIEWED_SOURCE_CHANGED')
    source=raw.decode();tree=ast.parse(current)
    functions={node.name:ast.get_source_segment(current,node)for node in tree.body if isinstance(node,ast.FunctionDef)}
    names=('validate_conversation_context','dialogue_operation_memo','dialogue_model_history','compose_recovery_payload')
    if any(name not in functions for name in names):raise ValueError('MINI_V6_HELPERS_CHANGED')
    source=source.replace('def validate_request(', '\n\n'.join(functions[name]for name in names)+'\n\n\ndef validate_request(',1)
    for name in('validate_request','validate_decision','validate_web_question'):
        nodes=[node for node in ast.parse(source).body if isinstance(node,ast.FunctionDef)and node.name==name]
        if len(nodes)!=1:raise ValueError('MINI_V6_VALIDATOR_TARGET_CHANGED')
        source=source.replace(ast.get_source_segment(source,nodes[0]),functions[name],1)
    engine=next(node for node in tree.body if isinstance(node,ast.ClassDef)and node.name=='DialogueEngine')
    methods={node.name:ast.get_source_segment(current,node)for node in engine.body if isinstance(node,ast.FunctionDef)}
    old_engine=next(node for node in ast.parse(source).body if isinstance(node,ast.ClassDef)and node.name=='DialogueEngine')
    old=next(node for node in old_engine.body if isinstance(node,ast.FunctionDef)and node.name=='_received_screening_child')
    source=source.replace(ast.get_source_segment(source,old),methods['_received_screening_child'],1)
    # The derived image is Mini-only. Do not introduce a backend selector or
    # historical Hermes import just to project this one guarded read method.
    known=_chart_receipt_preimage(methods['known_compose_response'])
    needle="self.backend!=MINI_BACKEND or "
    if known.count(needle)!=1:raise ValueError('MINI_V6_MINI_ONLY_METHOD_CHANGED')
    known=known.replace(needle,'',1)
    source=source.replace('    def completed_screening(self, request):','    '+known+'\n    def completed_screening(self, request):',1)
    patches={
        '                history = self.memory.history(conversation, max_chars=8000, max_messages=12)':
        '                history = dialogue_model_history(self.memory,request)',
        "                memo_request = ({key: value for key, value in request.items()\n                    if key != 'deadline_epoch'} if request['phase'].startswith('COMPOSE_') else request)":
        '                memo_request = dialogue_operation_memo(request)',
        "            operation_id = 'delegated-model:' + request['request_id']\n":
        "            operation_id = 'delegated-model:' + request['request_id']\n"
        "            recovered=self.known_compose_response(request)\n"
        "            if recovered is not None:\n"
        "                need(not self.stopping.is_set() and self.configuration_ready(),'DIALOGUE_UNAVAILABLE')\n"
        "                validate_request(request,now=self.clock())\n"
        "                return validate_result(recovered,request)\n"}
    for before,after in patches.items():
        if source.count(before)!=1:raise ValueError('MINI_V6_PROCESS_TARGET_CHANGED')
        source=source.replace(before,after,1)
    if any(isinstance(node,ast.ImportFrom)and 'hermes'in(node.module or'')for node in ast.parse(source).body):
        raise ValueError('MINI_HERMES_IMPORT_REFUSED')
    # The retained daemon predates configurable provider identity. Bind both
    # runtime validation and health to the exact client shipped in this image.
    prior_model = "'model':'gpt-5-mini'"
    if source.count(prior_model)!=2:
        raise ValueError('MINI_PROVIDER_IDENTITY_PREIMAGE_CHANGED')
    source=source.replace(prior_model,"'model':OpenAIDialogue.model")
    return apply_reviewed_analysis_guards(source, current).encode()


# The COMPOSE hash must use the same phase policy as the actual provider call.
# Reproduce the signed preimages before applying those two changes in V5.
_ENTRY_SL_RECOVERY = (
    ('from .llm import INSTRUCTIONS,COMPOSE_TASK_HEADER,dialogue_schema,MAX_MODEL_INPUT_BYTES',
     'from .llm import COMPOSE_TASK_HEADER,dialogue_schema,MAX_MODEL_INPUT_BYTES'),
    ('instructions=INSTRUCTIONS+',
     "instructions=OpenAIDialogue.instructions(request['phase'],request['reply'])+"),
)


def build_terra_v3_source(root=ROOT):
    """Verify the exact installed service from which the V4 layer is derived."""
    source=apply_context_privacy_policy(build_v5_source(root),root).decode()
    source=source.replace('def known_compose_response(self,request,operation=None):',
                          'def known_compose_response(self,request):',1)
    source=source.replace("operation=operation or 'delegated-model:'","operation='delegated-model:'",1)
    for before,after in _ENTRY_SL_RECOVERY:
        if source.count(after)!=1:
            raise ValueError('MINI_TERRA_COMPOSE_PREIMAGE_CHANGED')
        source=source.replace(after,before,1)
    # Reproduce the old symbol grammar before verifying the signed parent.
    source=source.replace('[A-Z0-9]{1,20}USDT','[A-Z0-9]{2,20}USDT')
    raw=source.replace(MODEL_SOURCE_SHA256,TERRA_V3_MODEL_SHA256,1).encode()
    if sha256(raw)!=TERRA_V3_SERVICE_SHA256:
        raise ValueError('MINI_TERRA_V3_PREIMAGE_CHANGED')
    return raw


def apply_quota_recovery(raw,reviewed):
    """Project only the quota-aware caller, archive and known-response lookup."""
    if sha256(raw)!=TERRA_V3_SERVICE_SHA256 or sha256(reviewed.encode())!=CANONICAL_SERVICE_SHA256:
        raise ValueError('MINI_TERRA_QUOTA_PARENT_CHANGED')
    def body(text,name):
        nodes=[node for node in ast.walk(ast.parse(text)) if isinstance(node,ast.FunctionDef) and node.name==name]
        if len(nodes)!=1:raise ValueError('MINI_TERRA_QUOTA_METHOD_UNVERIFIED')
        return ast.get_source_segment(text,nodes[0])
    source=raw.decode()
    for name in ('_archive_compose_request','known_compose_response'):
        projected=body(reviewed,name).replace('self.backend!=MINI_BACKEND or ','',1)
        if name == 'known_compose_response':
            projected = _chart_receipt_preimage(projected)
        source=source.replace(body(source,name),projected,1)
    process=body(reviewed,'process')
    start="            operation_id = 'delegated-model:' + request['request_id']\n"
    stop='            if recovered is not None:\n'
    if process.count(start)!=1 or process.count(stop)!=1:
        raise ValueError('MINI_TERRA_QUOTA_PROCESS_UNVERIFIED')
    caller=process[process.index(start):process.index(stop)].replace('self.backend == MINI_BACKEND and ','',1)
    old=start+'            recovered=self.known_compose_response(request)\n'
    if source.count(old)!=1 or source.count(TERRA_V3_MODEL_SHA256)!=1 or 'self.backend' in caller:
        raise ValueError('MINI_TERRA_QUOTA_TARGET_UNVERIFIED')
    source=source.replace(old,caller,1).replace(TERRA_V3_MODEL_SHA256,TERRA_V4_MODEL_SHA256,1)
    return source.encode()


def build_terra_v4_source(root=ROOT):
    raw=apply_quota_recovery(build_terra_v3_source(root),(Path(root)/'agent/dialogue_service.py').read_text())
    if sha256(raw)!=TERRA_V4_SERVICE_SHA256:
        raise ValueError('MINI_TERRA_QUOTA_DERIVED_SOURCE_CHANGED')
    return raw


def build_terra_v5_source(root=ROOT):
    source=build_terra_v4_source(root).decode()
    for before,after in (*_ENTRY_SL_RECOVERY,(TERRA_V4_MODEL_SHA256,TERRA_V5_MODEL_SHA256)):
        if source.count(before)!=1:
            raise ValueError('MINI_TERRA_ENTRY_SL_TARGET_CHANGED')
        source=source.replace(before,after,1)
    raw=source.encode()
    if sha256(raw)!=TERRA_V5_SERVICE_SHA256:
        raise ValueError('MINI_TERRA_ENTRY_SL_SOURCE_CHANGED')
    return raw


def build_terra_v6_source(root=ROOT):
    source=build_terra_v5_source(root).decode()
    if source.count('[A-Z0-9]{2,20}USDT')!=4 or source.count(TERRA_V5_MODEL_SHA256)!=1:
        raise ValueError('MINI_TERRA_SINGLE_BASE_TARGET_CHANGED')
    source=source.replace('[A-Z0-9]{2,20}USDT','[A-Z0-9]{1,20}USDT')
    raw=source.replace(TERRA_V5_MODEL_SHA256,TERRA_V6_MODEL_SHA256,1).encode()
    if sha256(raw)!=TERRA_V6_SERVICE_SHA256:
        raise ValueError('MINI_TERRA_SINGLE_BASE_SOURCE_CHANGED')
    return raw


def _bind_client(source, previous, reviewed, expected):
    parent, client = previous.encode(), reviewed.encode()
    if source.count(parent) != 1 or client in source:
        raise ValueError('MINI_TERRA_CLIENT_PARENT_CHANGED')
    raw = source.replace(parent, client, 1)
    if sha256(raw) != expected:
        raise ValueError('MINI_TERRA_CLIENT_BINDING_CHANGED')
    compile(raw, 'retained-mini-dialogue-service.py', 'exec')
    return raw


def build_terra_v8_source(root=ROOT):
    """Reproduce the installed chart-only service before binding the new client."""
    return _bind_client(build_terra_v6_source(root), TERRA_V6_MODEL_SHA256,
                        TERRA_V8_MODEL_SHA256, TERRA_V8_SERVICE_SHA256)


def build_source(root=ROOT):
    parent = build_terra_v8_source(root)
    if parent.count(CHART_RECEIPT.encode()) != 1:
        raise ValueError('MINI_RECEIPT_PARENT_CHANGED')
    retained = parent.replace(CHART_RECEIPT.encode(), MINI_RECEIPT.encode(), 1)
    return _bind_client(retained, TERRA_V8_MODEL_SHA256, MODEL_SOURCE_SHA256, SOURCE_SHA256)


def prepare(root=ROOT):
    root = Path(root)
    raw = build_source(root)
    model = (root/'agent/llm.py').read_bytes()
    if sha256(model) != MODEL_SOURCE_SHA256:
        raise ValueError('MINI_MODEL_SOURCE_CHANGED')
    prompt=(root/'agent/native_prompt_composition.py').read_bytes()
    if sha256(prompt)!=PROMPT_SOURCE_SHA256:
        raise ValueError('MINI_SHARED_PROMPT_SOURCE_CHANGED')
    status=(root/'agent/native_status_bridge.py').read_bytes()
    if sha256(status)!=UNCHANGED_SOURCES['agent/native_status_bridge.py']:
        raise ValueError('MINI_RETAINED_DEPENDENCY_CHANGED')
    payload = {GENERATED:raw,GENERATED_LLM:model,GENERATED_PROMPT:prompt,GENERATED_STATUS:status}
    # Validate every existing input before writing any of the files.
    for name,value in payload.items():
        target=root/name
        if (target.exists() or target.is_symlink()) and (target.is_symlink() or target.read_bytes()!=value):
            raise ValueError('MINI_GENERATED_SOURCE_CONFLICT')
    for name,value in payload.items():
        target=root/name
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not target.exists():
            with target.open('xb') as stream:
                stream.write(value)
            target.chmod(0o444)
    return {'profile': PROFILE, 'base_image': BASE_IMAGE,
        'base_source_commit': BASE_COMMIT, 'base_source_sha256': BASE_SHA256,
        'shared_utc_patch': UTC_PATCH, 'source_sha256': sha256(raw),
        'source_path': str(GENERATED), 'model': 'gpt-5.4-mini',
        'source_files':{'agent/dialogue_service.py':SOURCE_SHA256,'agent/llm.py':MODEL_SOURCE_SHA256,
            'agent/native_prompt_composition.py':PROMPT_SOURCE_SHA256,
            'agent/native_status_bridge.py':sha256(status)},
        'hermes_runtime_inherited': False, 'deployment_authorized': False}


if __name__ == '__main__':
    print(json.dumps(prepare(), sort_keys=True))
