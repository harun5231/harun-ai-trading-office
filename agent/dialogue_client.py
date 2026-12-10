"""Bounded UDS-only reasoning client; callers retain all dispatch authority."""
import json
import math
import os
from pathlib import Path
import re
import socket
import stat
import time

from .dialogue_service import (DialogueError, MAX_BODY, MAX_RESPONSE, PUBLIC_ERRORS,
    canonical, decode_json, need, peer_uid, private_secret, receive,
    validate_conversation_context, validate_request, validate_result, validate_screening_lookup_request,
    validate_screening_lookup_result, SCREENING_RECEIPT_LOOKUP)


DIALOGUE_TRANSPORT_TIMEOUT_SECONDS = 50.0


class DialogueClient:
    supports_screening_receipt_lookup = True

    def __init__(self, socket_path, token_file, *, caller_uid=10001, server_uid=10002):
        self.path,self.token_file = Path(socket_path),str(token_file)
        self.caller_uid,self.server_uid = caller_uid,server_uid
        self._native_analysis_receipts = None

    def bind_native_analysis_receipts(self, archive_root, active_scope):
        """Bind read-only review reuse to this browser actor's active room."""
        root = Path(archive_root)
        need(self._native_analysis_receipts is None and root.is_absolute() and callable(active_scope),
             'DIALOGUE_AUTHENTICATION_FAILED')
        self._native_analysis_receipts = root, active_scope

    def request(self, value):
        try:
            return self._request(value)
        except DialogueError:
            raise
        except (OSError,ValueError,UnicodeError,TypeError,RecursionError):
            raise DialogueError('DIALOGUE_UNAVAILABLE') from None

    def compose(self, value):
        """Same authenticated transport; drafting does not dispatch browser UI."""
        need(type(value) is dict and value.get('phase', '').startswith('COMPOSE_'),
             'DIALOGUE_REQUEST_INVALID')
        result = self.request(value)
        need(result['decision']['action'] == 'PROMPT' and result['needs_followup'] is False,
             'DIALOGUE_MODEL_RESULT_INVALID')
        return result

    def completed_screening(self, value):
        """Read a completed SCREENING memo without initiating any model work."""
        try:
            return self._request(value, screening_lookup=True)
        except DialogueError:
            raise
        except (OSError,ValueError,UnicodeError,TypeError,RecursionError):
            raise DialogueError('DIALOGUE_UNAVAILABLE') from None

    def _completed_native_analysis(self, request):
        if self._native_analysis_receipts is None or request.get('analysis_snapshot') is not True:
            return None
        from .native_analysis_receipt import KIND, MAX_REVIEW_BYTES, digest, prefix
        from .native_chart_followup import _directory, _private_file
        from .native_data_files import _owner_top50

        root, active_scope = self._native_analysis_receipts
        active = active_scope()
        need(type(active) is tuple and len(active) == 2, 'DIALOGUE_OPERATION_UNKNOWN')
        payload, room = active
        context = request['conversation_context']
        identity = {'operation': context['native_operation'], 'request_sha256': context['native_request_sha256']}
        need(type(payload) is dict and _owner_top50(payload) and room == request['conversation_id']
             and all(payload.get(key) == expected for key, expected in identity.items()), 'DIALOGUE_OPERATION_UNKNOWN')
        turns = validate_conversation_context(request)
        transcript = digest(turns)
        expected_id = digest(dict(identity, reply_sha256=request['reply_sha256'],
                                 phase=request['phase'], transcript_sha256=transcript))
        need(expected_id == request['request_id'], 'DIALOGUE_OPERATION_ID_MISMATCH')
        name = prefix(payload) + expected_id + '.json'
        directory = _directory(root)
        try:
            try:
                os.stat(name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                return None
            raw = _private_file(directory, name, MAX_REVIEW_BYTES)
        finally:
            os.close(directory)
        receipt = json.loads(raw)
        bindings = dict(identity, schema_version=1, kind=KIND, payload_sha256=digest(payload),
                        request_id=expected_id, reply_sha256=request['reply_sha256'], transcript_sha256=transcript,
                        conversation_id=room, phase='ANALYSIS')
        need(type(receipt) is dict and canonical(receipt).encode() == raw and set(receipt) == bindings.keys() | {
                'request', 'response', 'observed_at', 'context_sha256'}
             and all(type(receipt[key]) is type(value) and receipt[key] == value for key, value in bindings.items()),
             'DIALOGUE_OPERATION_UNKNOWN')
        old_request = receipt['request']
        observed = receipt['observed_at']
        context_sha = receipt['context_sha256']
        need(type(observed) in (int, float) and 0 < observed <= time.time()
             and type(context_sha) is str and re.fullmatch(r'[a-f0-9]{64}', context_sha)
             and (len(turns) != 2 or context_sha == digest(payload['context']))
             and type(old_request) is dict and set(old_request) == set(request)
             and type(old_request.get('deadline_epoch')) in (int, float)
             and math.isfinite(old_request['deadline_epoch']) and 0 < old_request['deadline_epoch'] <= observed + 90
             and canonical({key: value for key, value in old_request.items() if key != 'deadline_epoch'})
                 == canonical({key: value for key, value in request.items() if key != 'deadline_epoch'}),
             'DIALOGUE_OPERATION_UNKNOWN')
        validate_request(request)
        return validate_result(receipt['response'], request)

    def _request(self, value, *, screening_lookup=False):
        value = validate_request(decode_json(canonical(value).encode()))
        if value['phase'] == 'COMPOSE_ANALYSIS':
            from .native_market_context import INTERVALS
            # The response is revalidated against the same candle window.
            # Defer before contacting Mini if that window cannot cover the call.
            market = value['market_context']
            complete_by = min(value['deadline_epoch'], time.time() + DIALOGUE_TRANSPORT_TIMEOUT_SECONDS)
            server_ms = market['server_time_ms']
            at_completion = int(server_ms + (complete_by - market['observed_at']) * 1000)
            need(all(at_completion // interval == server_ms // interval for interval in INTERVALS.values()),
                 'DIALOGUE_COMPOSE_CANDLE_ROLLOVER_IMMINENT')
        if screening_lookup:
            validate_screening_lookup_request(value)
        need(os.geteuid() == self.caller_uid, 'DIALOGUE_AUTHENTICATION_FAILED')
        if not screening_lookup:
            completed = self._completed_native_analysis(value)
            if completed is not None:
                return completed
        path = self.path
        need(path.is_absolute(), 'DIALOGUE_AUTHENTICATION_FAILED')
        for parent in path.parents:
            need(stat.S_ISDIR(parent.lstat().st_mode), 'DIALOGUE_AUTHENTICATION_FAILED')
        info = path.lstat()
        need(stat.S_ISSOCK(info.st_mode) and info.st_uid == self.server_uid
             and stat.S_IMODE(info.st_mode) == 0o660, 'DIALOGUE_AUTHENTICATION_FAILED')
        token = private_secret(self.token_file,uid=self.caller_uid)
        body = {'kind': SCREENING_RECEIPT_LOOKUP, 'request': value} if screening_lookup else value
        raw = canonical(body).encode()
        need(len(raw) <= MAX_BODY, 'DIALOGUE_BODY_LIMIT')
        deadline = time.monotonic()+min(DIALOGUE_TRANSPORT_TIMEOUT_SECONDS,value['deadline_epoch']-time.time())
        wire = ('POST /v1/dialogue HTTP/1.1\r\nHost: localhost\r\n'
            'Content-Type: application/json\r\nAuthorization: Bearer '+token+
            '\r\nContent-Length: '+str(len(raw))+'\r\nConnection: close\r\n\r\n').encode()+raw
        try:
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as connection:
                connection.settimeout(max(0.001,deadline-time.monotonic()))
                connection.connect(str(path))
                need(peer_uid(connection) == self.server_uid, 'DIALOGUE_PEER_REFUSED')
                validate_request(value)
                connection.sendall(wire)
                result = b''
                while b'\r\n\r\n' not in result:
                    result += receive(connection,min(4096,8193-len(result)),deadline)
                    need(len(result)<=8192 or b'\r\n\r\n' in result,'DIALOGUE_HTTP_INVALID')
                headers,body = result.split(b'\r\n\r\n',1)
                try:rows=headers.decode('ascii').split('\r\n')
                except UnicodeError:raise DialogueError('DIALOGUE_HTTP_INVALID') from None
                need(re.fullmatch(r'HTTP/1\.[01] (200|400|403|503) [A-Za-z ]{1,32}',rows[0])
                     and len(rows)<=33,'DIALOGUE_HTTP_INVALID')
                status=int(rows[0].split()[1])
                parsed={}
                for row in rows[1:]:
                    name,sep,item=row.partition(':')
                    need(sep and re.fullmatch(r'[A-Za-z-]{1,40}',name)
                         and name.lower() not in parsed,'DIALOGUE_HTTP_INVALID')
                    parsed[name.lower()]=item.strip()
                need(parsed.get('content-type')=='application/json' and 'transfer-encoding' not in parsed
                     and re.fullmatch(r'[0-9]{1,6}',parsed.get('content-length','')),'DIALOGUE_HTTP_INVALID')
                size=int(parsed['content-length'])
                need(0<size<=MAX_RESPONSE and len(body)<=size,'DIALOGUE_RESPONSE_LIMIT')
                while len(body)<size:
                    body+=receive(connection,min(4096,size-len(body)),deadline)
                response=decode_json(body)
                if status != 200:
                    need(type(response) is dict and set(response)=={'schema_version','ok','error'}
                         and type(response['schema_version']) is int and response['schema_version']==1
                         and response['ok'] is False and response['error'] in PUBLIC_ERRORS,
                         'DIALOGUE_HTTP_INVALID')
                    raise DialogueError(response['error'])
                validate_request(value)
                return (validate_screening_lookup_result(response, value) if screening_lookup
                        else validate_result(response,value))
        except DialogueError:
            raise
        except (OSError,ValueError,UnicodeError,TypeError):
            raise DialogueError('DIALOGUE_UNAVAILABLE') from None
