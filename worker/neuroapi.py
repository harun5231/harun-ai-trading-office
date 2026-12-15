"""Official NeuroAPI, smart/non-streaming structured output. Never broker execution."""
from dataclasses import dataclass
from fractions import Fraction
import hashlib
import json
import os
import re
import time
from pathlib import Path
from .core import Review,number,Signal,D
from .diagnostics import safe_code,validation_code
from .http_client import request
from .neuroapi_request import build_request_body

BASE='https://api.neurobro.ai/api/v1'
SYMBOL_PATTERN=r'^[A-Z0-9]{2,18}USDT$'
SCREEN_SCHEMA={'type':'object','properties':{'symbols':{'type':'array','description':'Exactly two distinct active Binance USD-M Futures trading symbols.','items':{'type':'string','pattern':SYMBOL_PATTERN,'description':'Exact uppercase Binance USD-M Futures trading symbol ending in USDT. BTCUSDT is a format example only, not a coin recommendation.'},'minItems':2,'maxItems':2,'uniqueItems':True}},'required':['symbols'],'additionalProperties':False}
# One-slot research uses a separate exact contract; legacy two-slot stays unchanged.
import copy
SCREEN_ONE_SCHEMA=copy.deepcopy(SCREEN_SCHEMA)
SCREEN_ONE_SCHEMA['properties']['symbols'].update(minItems=1,maxItems=1,description='Exactly one active Binance USD-M Futures trading symbol.')

def screening_count(schema):
    if schema==SCREEN_SCHEMA:return 2
    if schema==SCREEN_ONE_SCHEMA:return 1
    return None

NUM={'type':'number','exclusiveMinimum':0}
PRICE={**NUM,'type':['number','null'],'description':'Price must conform exactly to Binance tickSize and applicable price limits supplied in context; do not round after generation.'}
SETUP_SCHEMA={'type':'object','description':'LONG/SHORT require positive entry, TP, SL and declared reward/risk. HOLD requires all numeric fields null and creates no order.','properties':{'symbol':{'type':'string'},'side':{'type':'string','enum':['LONG','SHORT','HOLD']},
 'limit_entry':PRICE,'take_profit':{**PRICE,'description':'Original model TP proposal; preserve this price. The worker normalizes the final order TP to net risk:reward 1:2 using fees and the supplied adverse exit reserve.'},'stop_loss':PRICE,
 'risk_reward':{**NUM,'type':['number','null'],'description':'Declared gross reward divided by risk; LONG/SHORT require at least 2. HOLD requires null.'}},
 'required':['symbol','side','limit_entry','take_profit','stop_loss','risk_reward'],'additionalProperties':False}

# The legacy request schema is immutable for cached/in-flight paid requests.
# V4 keeps the internal result fields, while the conversational adapter handles
# the natural Indonesian summary and computes its declared ratio from levels.
SETUP_SCHEMA_V4=copy.deepcopy(SETUP_SCHEMA)
SETUP_SCHEMA_V4['description']='Keputusan akhir untuk coin ini: LONG/SHORT dengan ENTRY, rekomendasi TP dan SL yang jelas; HOLD pasar memakai level null. Quantity dan TP eksekusi bersih 2R dihitung Risk Manager.'
SETUP_SCHEMA_V4['properties']['take_profit']['description']='Rekomendasi TP asli Neurobro disimpan terpisah. Risk Manager boleh menormalkan hanya TP eksekusi ke nominal keuntungan bersih dua kali risiko Office tanpa persetujuan ulang.'
SETUP_SCHEMA_V4['properties']['risk_reward']['description']='Rasio harga rekomendasi Neurobro, dihitung dari level yang bersumber jelas. Dicatat untuk audit, bukan syarat penolakan sebelum normalisasi TP V4.'

def api_key():
    try:
        file=os.environ.get('NEUROBRO_API_KEY_FILE')
        key=Path(file).read_text().strip() if file else os.environ.get('NEUROBRO_API_KEY','').strip()
        if not key or len(key)>512 or not key.isascii() or any(c.isspace() for c in key):return ''
        return key
    except OSError:return ''

def health_check(key=None,transport=request):
    """Authenticated provider health GET without opening or initializing state."""
    key=api_key() if key is None else key
    if not key:raise Review('NEUROAPI_NOT_CONFIGURED')
    try:
        headers={'X-API-Key':key,'Accept':'application/json','User-Agent':'harun-office/1.0'}
        code,_,data=transport('GET',BASE+'/health',headers,timeout=15)
        if code!=200 or not isinstance(data,dict) or data.get('authenticated') is not True or data.get('status')!='healthy':raise Review('NEUROAPI_UNAVAILABLE')
        return 'NEUROAPI_CONNECTED'
    except Exception:raise Review('NEUROAPI_UNAVAILABLE') from None

def selections(output,catalog,count=2):
    if type(count) is not int or count not in (1,2):raise Review("INVALID_SCREENING_COUNT")
    if not isinstance(output,dict) or set(output)!={'symbols'}:raise Review('INVALID_SCREENING_SCHEMA')
    values=output['symbols']
    if not isinstance(values,list) or len(values)!=count or any(not isinstance(v,str) for v in values) or len(set(values))!=count:raise Review('INVALID_SCREENING_COUNT')
    if any(not re.fullmatch(SYMBOL_PATTERN,v) or v not in catalog for v in values):raise Review('INVALID_SCREENING_SYMBOL')
    return values

NUMERIC_FIELDS=('limit_entry','take_profit','stop_loss','risk_reward')
def setup_number(value):
    # Real transport parses JSON decimals directly into Decimal, never binary float.
    if isinstance(value,bool) or not isinstance(value,(int,D)):raise Review('INVALID_NUMERIC_TYPE')
    value=D(value)
    if not value.is_finite() or value<=0 or abs(value.adjusted())>63:raise Review('INVALID_NUMERIC_VALUE')
    try:return number(format(value,'f'))
    except Review:raise Review('INVALID_NUMERIC_VALUE') from None

@dataclass(frozen=True)
class Hold:
    symbol: str
    side: str = 'HOLD'

def setup(output,expected,*,require_declared_rr=True,require_gross_rr=True):
    if not isinstance(output,dict) or set(output)!=set(SETUP_SCHEMA['required']):raise Review('INVALID_SETUP_SCHEMA')
    if output['symbol']!=expected or not isinstance(expected,str) or not re.fullmatch(r'[A-Z0-9]{1,18}USDT',expected) or output['side'] not in ('LONG','SHORT','HOLD'):raise Review('INVALID_SETUP_SYMBOL_SIDE')
    if output['side']=='HOLD':
        if any(output[k] is not None for k in NUMERIC_FIELDS):raise Review('INVALID_SETUP_SCHEMA')
        return Hold(expected)
    # Native V4 keeps the wire shape but a ranked ENTRY/SL-only decision
    # has neither a proposed TP nor a proposed ratio. Never invent either.
    if (not require_declared_rr and not require_gross_rr
            and output['take_profit'] is None and output['risk_reward'] is None):
        e,sl=setup_number(output['limit_entry']),setup_number(output['stop_loss'])
        if not (sl<e if output['side']=='LONG' else e<sl):raise Review('INVALID_ENTRY_TP_SL')
        return Signal(expected,output['side'],e,None,sl)
    e,tp,sl,rr=[setup_number(output[k]) for k in NUMERIC_FIELDS]
    if not (sl<e<tp if output['side']=='LONG' else tp<e<sl):raise Review('INVALID_ENTRY_TP_SL')
    if require_declared_rr and rr<2:raise Review('RISK_REWARD_BELOW_2')
    # Compare distances exactly; no rounding/equality assumption for declared RR.
    if require_gross_rr and abs(Fraction(tp)-Fraction(e))<2*abs(Fraction(e)-Fraction(sl)):raise Review('RISK_REWARD_BELOW_2')
    return Signal(expected,output['side'],e,tp,sl)

def canonical_output(value,schema,catalog=None):
    # Cache only reconstructed validated fields, never provider envelope/prose.
    if screening_count(schema) is not None:
        if not isinstance(catalog,dict) or not catalog:raise Review('SCREENING_CATALOG_REQUIRED')
        symbols=selections(value,catalog,screening_count(schema))
        return json.dumps({'symbols':list(symbols)})
    if schema in (SETUP_SCHEMA,SETUP_SCHEMA_V4):
        signal=setup(value,value.get('symbol'),require_declared_rr=False,require_gross_rr=False)
        if signal.side!='HOLD' and signal.tp is None and schema!=SETUP_SCHEMA_V4:
            raise Review('INVALID_SETUP_SCHEMA')
        fields={'symbol':signal.symbol,'side':signal.side,**{k:setup_number(value[k]) if value[k] is not None else None for k in NUMERIC_FIELDS}}
        return '{'+','.join(json.dumps(k)+':'+(format(v,'f') if isinstance(v,D) else json.dumps(v)) for k,v in fields.items())+'}'
    raise Review('INVALID_OUTPUT_SCHEMA')

class ResearchPaused(Review):
    """The current ask invocation has definitely started no HTTP request."""


class NeuroAPI:
    def __init__(self,ledger,key=None,transport=request,sleep=time.sleep):
        self.db=ledger.db;self._key=api_key() if key is None else key;self.transport=transport;self.sleep=sleep
        self.db.execute('CREATE TABLE IF NOT EXISTS api_requests(operation TEXT PRIMARY KEY, idempotency TEXT, body_hash TEXT, state TEXT, created REAL, attempts INTEGER, output TEXT)')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            if 'failure_code' not in {r[1] for r in self.db.execute('PRAGMA table_info(api_requests)')}:
                self.db.execute('ALTER TABLE api_requests ADD COLUMN failure_code TEXT')
            self.db.execute('COMMIT')
        except BaseException:self.db.execute('ROLLBACK');raise
    def record_validation(self,operation,error):
        self.db.execute("UPDATE api_requests SET failure_code=? WHERE operation=? AND state='COMPLETE'",(validation_code(error),operation))

    def require_key(self):
        if not self._key:raise Review('NEUROAPI_NOT_CONFIGURED')
    def _headers(self,json_body=False):
        headers={'X-API-Key':self._key,'Accept':'application/json','User-Agent':'harun-office/1.0'}
        if json_body:headers['Content-Type']='application/json'
        return headers
    def health(self):
        return health_check(self._key,self.transport)
    def ask(self,operation,prompt,schema,validate,context=None,*,catalog=None,continue_if=None):
        if continue_if is not None and not callable(continue_if):raise Review('INVALID_CONTINUATION_GUARD')
        def permitted():
            if continue_if is None:return True
            try:return continue_if() is True
            except Exception:return False
        if not permitted():raise ResearchPaused('RESEARCH_PAUSED')
        self.require_key()
        if screening_count(schema) is not None and (not isinstance(catalog,dict) or not catalog):raise Review('SCREENING_CATALOG_REQUIRED')
        body=build_request_body(prompt,schema,context)
        digest=hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()
        self.db.execute('BEGIN IMMEDIATE')
        try:
            old=self.db.execute('SELECT * FROM api_requests WHERE operation=?',(operation,)).fetchone()
            if old:
                if old['body_hash']!=digest or old['state']!='COMPLETE':raise Review('NEUROAPI_REQUEST_NEEDS_REVIEW')
                value=json.loads(old['output'],parse_float=D);validate(value);canonical_output(value,schema,catalog);self.db.execute('COMMIT');return value
            # Retain the legacy nullable column without relying on provider replay.
            idem=None
            self.db.execute('INSERT INTO api_requests(operation,idempotency,body_hash,state,created,attempts,output) VALUES(?,?,?,?,?,?,?)',(operation,idem,digest,'PENDING',time.time(),0,None))
            self.db.execute('COMMIT')
        except BaseException:self.db.execute('ROLLBACK');raise
        failure='LOCAL_PROCESSING_FAILED';sent=False
        try:
            for attempt in range(3):
                if not permitted():
                    failure='RESEARCH_PAUSED';raise Review(failure)
                self.db.execute('UPDATE api_requests SET attempts=attempts+1 WHERE operation=?',(operation,))
                if not permitted():
                    failure='RESEARCH_PAUSED';raise Review(failure)
                failure='NETWORK_UNCERTAIN'
                sent=True
                code,headers,data=self.transport('POST',BASE+'/agent/ask',self._headers(json_body=True),body,timeout=90)
                failure='HTTP_'+str(code) if type(code) is int and 100<=code<=599 else 'INVALID_RESPONSE_ENVELOPE'
                if code==200:
                    failure='INVALID_RESPONSE_ENVELOPE'
                    if not isinstance(data,dict) or data.get('mode')!='smart' or 'answer' not in data or data['answer'] is not None:raise Review(failure)
                    failure='INVALID_OUTPUT_SCHEMA'
                    if not isinstance(data.get('output'),dict):raise Review(failure)
                    value=data['output'];failure='VALIDATION_REJECTED'
                    validate(value)
                    cached=canonical_output(value,schema,catalog)
                    failure='LOCAL_PROCESSING_FAILED'
                    self.db.execute("UPDATE api_requests SET state='COMPLETE',output=?,failure_code=NULL WHERE operation=?",(cached,operation))
                    return value
                if code not in (429,503) or attempt==2:raise Review('NEUROAPI_REQUEST_FAILED')
                if not permitted():
                    failure='RESEARCH_PAUSED';raise Review(failure)
                hinted=headers.get('retry-after','').strip()
                # Do not retry early when a present header cannot be interpreted safely.
                if hinted and not re.fullmatch(r'\d{1,6}',hinted):raise Review('NEUROAPI_RETRY_DEFERRED')
                delay=int(hinted) if hinted else 2**attempt
                if delay>30:raise Review('NEUROAPI_RETRY_DEFERRED')
                self.sleep(max(1,delay))
        except Exception as exc:
            if failure=='RESEARCH_PAUSED' and not sent:
                # Only this newly inserted local claim is proven unsent. Never
                # delete an earlier attempt or reset an interrupted operation.
                self.db.execute("DELETE FROM api_requests WHERE operation=? AND state='PENDING'",(operation,))
                raise ResearchPaused('RESEARCH_PAUSED') from None
            if failure=='VALIDATION_REJECTED':failure=validation_code(exc)
            elif failure=='NETWORK_UNCERTAIN' and isinstance(exc,Review) and str(exc)=='INVALID_RESPONSE_ENVELOPE':failure='INVALID_RESPONSE_ENVELOPE'
            failure=safe_code(failure)
            # A received 422 is a terminal rejection of this request body.
            # Preserve it for audit; never replay it or invent model output.
            state='REJECTED_REQUEST_VALIDATION' if failure=='HTTP_422' else 'NEEDS_REVIEW'
            self.db.execute('UPDATE api_requests SET state=?,failure_code=? WHERE operation=?',(state,failure,operation))
            raise Review('NEUROAPI_REQUEST_NEEDS_REVIEW' if failure=='NETWORK_UNCERTAIN' else failure) from None
