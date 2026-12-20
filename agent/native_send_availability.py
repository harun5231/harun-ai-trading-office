"""Observe Neurobro's public send control on the existing browser owner thread.

Connectivity, readable history and permission to start a new Send are distinct.
Never clear a draft, synthesize a message, or use an observation as a receipt.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
import time

from .native_human_gate_status import _page_url


OBSERVATION = "neurobro-send-availability-v1.json"
REFRESH_SECONDS = 300
PUBLISH_SECONDS = 60
COMPOSER_JS = r"""root => {
    const doc = root.ownerDocument;
    const visible = e => {
        if (!e || e.closest('[hidden],[aria-hidden="true"],[data-message-id]')) return false;
        const box = e.getBoundingClientRect();
        if (box.width <= 0 || box.height <= 0 || box.bottom <= 0 || box.right <= 0 ||
            box.left >= doc.defaultView.innerWidth || box.top >= doc.defaultView.innerHeight) return false;
        for (let p = e; p; p = p.parentElement) {
            const s = getComputedStyle(p);
            if (s.visibility !== 'visible' || s.display === 'none' || s.opacity === '0') return false;
        }
        return true;
    };
    const all = (parent, selector) => [...parent.querySelectorAll(selector)].filter(visible);
    const fields = all(doc, "[data-slot='input-group'][role='group'] > textarea[name='input'][data-slot='input-group-control'], [data-tour='chat-area'] textarea");
    const unknown = ['UNVERIFIED',false];
    if (fields.length !== 1) return unknown;
    const field = fields[0];
    const group = field.closest("[data-slot='input-group'][role='group']");
    const trays = group ? all(group, ":scope > [data-slot='input-group-addon'][data-align='block-end']")
                        : [field.closest("[data-tour='chat-area']")];
    if (trays.length !== 1 || !trays[0]) return unknown;
    const actions = all(trays[0], "button,[role='button']");
    const label = s => (s || '').normalize('NFKC').replace(/\s+/g, ' ').trim().toLowerCase();
    const quota = /^(?:(?:batas|limit)(?: harian)? (?:telah |sudah )?tercapai|(?:daily |message |daily message )?limit reached)[.!]?$/;
    const limited = actions.filter(b => [b.innerText,b.getAttribute('aria-label'),b.title]
        .some(s => quota.test(label(s))));
    const sends = actions.filter(b => b.querySelector('svg.lucide-arrow-up'));
    if (limited.length === 0)
        return sends.length === 1 && !field.disabled && !field.readOnly &&
            field.getAttribute('aria-disabled') !== 'true' ? ['READY',false] : unknown;
    if (limited.length !== 1 || sends.some(b => b !== limited[0])) return unknown;
    const scope = field.closest('[role="presentation"]') || (group || field).parentElement;
    const risk = !scope || field.value.length || doc.activeElement === field ||
        scope.querySelector("img,[data-slot='attachment-group'],[data-slot='attachment'],div.mb-2.ml-4,[contenteditable='true']") ||
        [...doc.querySelectorAll('input[type=file]')].some(b => b.files && b.files.length) ||
        all(doc, "[role=dialog],[role=alertdialog],[aria-busy=true],[role=progressbar],button:has(svg.lucide-square),[data-streaming=true]").length;
    return ['LIMIT_REACHED', !risk];
}"""


# The site can put its quota notice above the composer. The native status
# then reports UNAVAILABLE and the ordinary composer observer never runs.
# Only dismiss this public information notice, never an upgrade or consent.
QUOTA_DIALOG_JS = r"""(root, dismiss) => {
    const doc = root.ownerDocument, view = doc.defaultView;
    const visible = el => {
        if (!el.isConnected || el.closest('[hidden],[inert],[aria-hidden=true]')) return false;
        const b = el.getBoundingClientRect();
        if (b.width <= 0 || b.height <= 0 || b.right <= 0 || b.bottom <= 0 ||
            b.left >= view.innerWidth || b.top >= view.innerHeight) return false;
        for (let p = el; p; p = p.parentElement) {
            const s = view.getComputedStyle(p);
            if (s.display === 'none' || s.visibility !== 'visible' || s.opacity === '0') return false;
        }
        return true;
    };
    const all = (scope, selector) => [...scope.querySelectorAll(selector)].filter(visible);
    const norm = s => String(s || '').normalize('NFKC').replace(/\s+/g, ' ').trim().toLowerCase();
    const rows = all(doc, '[role=dialog],[role=alertdialog]');
    if (view.location.origin !== 'https://app.neurobro.ai' || rows.length !== 1) return false;
    const modal = rows[0];
    const history = '[data-message-id],[data-message-author-role],article,pre,code';
    if (modal.closest(history) || modal.querySelector(history) ||
        modal.querySelector('input,textarea,select,form,iframe,embed,object,[contenteditable]') ||
        all(doc, 'iframe,input[type=password],input[autocomplete=one-time-code],'+
            '[aria-busy=true],[data-streaming=true],[role=progressbar]').length) return false;
    const text = norm(modal.innerText);
    if (text.length > 1200 || !/\bkamu sudah mencapai batas penggunaan hari ini\b/.test(text) ||
        !/\bdiatur ulang dalam\b/.test(text) ||
        /captcha|verifikasi|verify|password|kata sandi|login|masuk akun|konfirmasi|confirm|izin akses|checkout/.test(text))
        return false;
    const box = modal.getBoundingClientRect();
    if (!modal.contains(doc.elementFromPoint(box.left + box.width/2, box.top + box.height/2))) return false;
    if (dismiss !== true) return true;
    const close = all(modal, 'button').filter(b =>
        !b.form && !b.disabled && b.getAttribute('aria-disabled') !== 'true' &&
        !b.closest('a,[href],[formaction]') &&
        [b.getAttribute('aria-label'), b.title, b.textContent].some(s => /^(close|tutup)$/.test(norm(s))) &&
        !norm(b.innerText).replace(/^(close|tutup)$/, ''));
    if (close.length === 1) {
        const b = close[0], r = b.getBoundingClientRect();
        if (!b.contains(doc.elementFromPoint(r.left+r.width/2, r.top+r.height/2))) return false;
        b.click();
    } else if (!close.length) {
        // Escape is scoped to the re-identified notice, never a page-wide
        // keystroke. Unsupported sites remain blocked until a verified poll.
        modal.dispatchEvent(new view.KeyboardEvent('keydown',
            {key:'Escape',code:'Escape',bubbles:true,cancelable:true}));
    } else return false;
    return true;
}"""


def sample_composer(page):
    """Inspect one approved page. Return no document text or account identifiers."""
    try:
        url = _page_url(page)
        result = page.locator("html").evaluate(COMPOSER_JS, timeout=1500)
        _page_url(page, url)
        if (type(result) is list and len(result) == 2 and result[0] in ('LIMIT_REACHED','READY')
                and type(result[1]) is bool):
            return result[0], result[0] == 'LIMIT_REACHED' and result[1]
    except Exception:
        pass
    return 'UNVERIFIED', False


class SendAvailability:
    def __init__(self, delegated, actor, archive_root, *, clock=time.monotonic, wall=time.time):
        self.delegated = delegated
        self.actor = actor
        self.root = Path(archive_root)
        self.clock, self.wall = clock, wall
        self.state = 'UNVERIFIED'
        self.limited_at = self.recovered_at = self.last_refresh_at = None
        self.refresh_count = self.blocked_sends = 0
        self.blocked = False
        self.next_refresh = self.next_publish = self.next_notice = 0.0
        self.limit_url = None

    def _publish(self, now):
        # Read-only diagnostic for the observer. It is never read back to decide
        # whether to Send. A stale file must not lock a new browser session.
        if now < self.next_publish:
            return
        self.next_publish = now + PUBLISH_SECONDS
        data = dict(schema_version=1, state=self.state, observed_at=self.wall(),
                    limited_at=self.limited_at, recovered_at=self.recovered_at,
                    last_refresh_at=self.last_refresh_at, refresh_count=self.refresh_count,
                    blocked_sends=self.blocked_sends)
        try:
            with tempfile.NamedTemporaryFile('w', dir=self.root, delete=False) as out:
                try:
                    json.dump(data, out, allow_nan=False)
                    out.flush()
                    os.replace(out.name, self.root / OBSERVATION)
                finally:
                    Path(out.name).unlink(missing_ok=True)
        except OSError:
            pass

    def _can_refresh(self, page, allowed):
        # Only an idle, complete conversation can be refreshed. Re-read the
        # control and every owner gate at the boundary. Never navigate to a
        # different room or touch a login/challenge page.
        try:
            room = self.delegated.daily_room
            if (not callable(allowed) or allowed() is not True or room._connection is not None
                    or self.actor.stopping.is_set() or self.actor.sessions.active()
                    or self.actor._mode() != 'AUTOMATION'):
                return False
            _page_url(page, self.limit_url)
            rows = room.full_turns()
            if rows and (rows[-1].get('role') != 'assistant' or rows[-1].get('complete') is not True):
                return False
            return (self.delegated.bridge.status() == 'CONNECTED'
                    and sample_composer(page) == ('LIMIT_REACHED', True)
                    and _page_url(page, self.limit_url) == self.limit_url
                    and not self.actor.stopping.is_set() and not self.actor.sessions.active()
                    and room._connection is None and allowed() is True)
        except Exception:
            return False

    def quota_notice(self, allowed):
        """Poll an idle, owned page without sending anything or inferring a reset."""
        def owned():
            return (callable(allowed) and allowed() is True and not self.actor.stopping.is_set()
                    and not self.actor.sessions.active() and self.actor._mode() == 'AUTOMATION'
                    and self.delegated.daily_room._connection is None
                    and self.delegated.bridge._session_observation.get('reason') == 'VISIBLE_BLOCKING_DIALOG')
        try:
            if not owned():
                return
            page = self.delegated.bridge.page
            url = _page_url(page)
            target = page.locator('html')
            if target.evaluate(QUOTA_DIALOG_JS, False, timeout=1500) is not True:
                return
            _page_url(page, url)
            now = self.clock()
            if not self.blocked:
                self.blocked = True
                self.limited_at = self.wall()
                self.recovered_at = None
                self.next_publish = 0.0
            self.state = 'LIMIT_REACHED'
            self._publish(now)
            if now < self.next_notice or not owned() or _page_url(page, url) != url:
                return
            self.next_notice = now + REFRESH_SECONDS
            target.evaluate(QUOTA_DIALOG_JS, True, timeout=1500)
            # A subsequent native CONNECTED poll and a positive READY composer
            # observation must both succeed before the guard unblocks Send.
        except Exception:
            return

    def observe(self, *, idle=None):
        page = self.delegated.bridge.page
        now = self.clock()
        state, clean = sample_composer(page)
        if state != self.state:
            self.state = state
            self.next_publish = 0.0
        if state == 'LIMIT_REACHED':
            if not self.blocked:
                self.blocked = True
                self.limited_at = self.wall()
                self.recovered_at = None
                self.limit_url = None
            if self.limit_url != page.url:
                self.next_refresh = now + REFRESH_SECONDS
                self.limit_url = page.url
            if clean and now >= self.next_refresh and self._can_refresh(page, idle):
                self.next_refresh = now + REFRESH_SECONDS
                self.last_refresh_at = self.wall()
                self.refresh_count += 1
                self.next_publish = 0.0
                try:
                    page.reload(wait_until='domcontentloaded', timeout=7000)
                except Exception:
                    pass
                # A reload is never itself proof the quota has reset.
                self.state = 'UNVERIFIED'
        elif self.blocked and state == 'READY':
            self.blocked = False
            self.recovered_at = self.wall()
        self._publish(now)
        return self.state

    def before_send(self, *, followup=False):
        # The native login, provenance and upload checks still apply. Once
        # limited, an absent badge alone cannot unblock a send.
        status = self.delegated.bridge.status()
        if status != 'CONNECTED':
            if followup:
                raise self.delegated.native.OutcomeUnknown()
            raise self.delegated.native.NotSubmitted(status if status in
                {'LOGIN_REQUIRED', 'CHALLENGE_REQUIRED'} else 'UNAVAILABLE')
        self.observe()
        if not self.blocked:
            return
        self.blocked_sends += 1
        self.next_publish = 0.0
        self._publish(self.clock())
        if followup:
            # The original message may already have been posted. Do not make
            # the entire operation retryable as an unsent initial request.
            raise self.delegated.native.OutcomeUnknown()
        raise self.delegated.native.NotSubmitted('UNAVAILABLE')


def _install_office_status(actor):
    """Attach only an observation still active when native status returns."""
    original = getattr(actor, 'status', None)
    if not callable(original) or getattr(original, '_office_status', False) is True:
        return

    def observation():
        # Reopening automation replaces the bridge. Never retain a previous
        # bridge or consult the DOM from a status request thread.
        bridge = getattr(actor, '_bridge', None)
        return getattr(bridge, '_office_dialogue', None)

    def status(*args, **kwargs):
        current = observation()
        value = original(*args, **kwargs)
        if (type(value) is dict and value.get('provider') == 'NEUROBRO_WEB'
                and value.get('status') in ('CONNECTED', 'BUSY')
                and type(current) is tuple and len(current) == 2 and current is observation()):
            phase, symbol = current
            if (type(phase) is str and phase in ('COMPOSE', 'SEND', 'ANALYZE', 'REVIEW')
                    and type(symbol) is str and re.fullmatch(r'[A-Z0-9]{1,20}USDT', symbol)):
                return {**value, 'office_dialogue': {'phase': phase, 'symbol': symbol}}
        return value

    status._office_status = True
    try:
        actor.status = status
    except AttributeError:
        pass  # Older actors may not permit instance-level status extensions.


def install_send_availability(delegated, actor, archive_root):
    guard = SendAvailability(delegated, actor, archive_root)
    original = delegated.ask

    def status(*args, **kwargs):
        result = delegated.bridge.status(*args, **kwargs)
        allowed = kwargs.get('maintenance_allowed')
        if result == 'CONNECTED' and callable(allowed) and allowed() is True:
            guard.observe(idle=allowed)
        elif result == 'UNAVAILABLE':
            guard.quota_notice(allowed)
        # Keep reading the last reply and allow passive response recovery even
        # when the site has just exhausted its send allowance.
        return result

    def ask(*args, **kwargs):
        guard.before_send()
        return original(*args, **kwargs)

    delegated.status = status
    delegated.ask = ask
    delegated.fresh_charts.send_availability = guard
    _install_office_status(actor)
    return guard
