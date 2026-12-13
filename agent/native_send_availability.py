"""Observe Neurobro's public send control on the existing browser owner thread.

Connectivity, readable history and permission to start a new Send are distinct.
Never clear a draft, synthesize a message, or use an observation as a receipt.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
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
        self.next_refresh = self.next_publish = 0.0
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


def install_send_availability(delegated, actor, archive_root):
    guard = SendAvailability(delegated, actor, archive_root)
    original = delegated.ask

    def status(*args, **kwargs):
        result = delegated.bridge.status(*args, **kwargs)
        allowed = kwargs.get('maintenance_allowed')
        if result == 'CONNECTED' and callable(allowed) and allowed() is True:
            guard.observe(idle=allowed)
        # Keep reading the last reply and allow passive response recovery even
        # when the site has just exhausted its send allowance.
        return result

    def ask(*args, **kwargs):
        guard.before_send()
        return original(*args, **kwargs)

    delegated.status = status
    delegated.ask = ask
    delegated.fresh_charts.send_availability = guard
    return guard
