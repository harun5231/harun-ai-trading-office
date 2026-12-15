"""Read the public composer in an isolated Chromium page with all requests intercepted."""
import os
from pathlib import Path
import unittest

from agent.native_send_availability import sample_composer

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


CHROMIUM = Path(os.environ.get('HARUN_TEST_CHROMIUM_EXECUTABLE', '/usr/bin/chromium'))
URL = 'https://app.neurobro.ai/chat/fixture'
SEND = '<button disabled><svg class="lucide lucide-arrow-up" width="20" height="20"></svg></button>'
LIMIT = '<button disabled><span>Batas tercapai</span></button>'


def composer(action=SEND, *, draft='', preview=''):
    return f'''<div role="presentation">{preview}
        <div role="group" data-slot="input-group">
            <textarea data-slot="input-group-control" name="input">{draft}</textarea>
            <div data-slot="input-group-addon" data-align="block-end">
                <button type="button" aria-label="Attach">+</button>{action}
            </div>
        </div>
    </div>'''


@unittest.skipUnless(sync_playwright and CHROMIUM.is_file(), 'Requires Playwright and isolated Chromium')
class NativeSendAvailabilityDOMTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        manager = sync_playwright().start()
        cls.addClassCleanup(manager.stop)
        cls.browser = manager.chromium.launch(
            executable_path=str(CHROMIUM), chromium_sandbox=True, headless=True,
            args=['--disable-dev-shm-usage', '--disable-background-networking', '--disable-component-update'])
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        context = self.browser.new_context(service_workers='block')
        self.addCleanup(context.close)
        self.page = context.new_page()
        self.page.set_default_timeout(2500)
        self.requests = []

        def fixture(route):
            self.requests.append(route.request.url)
            if route.request.url != URL or len(self.requests) != 1:
                route.abort()
                return
            route.fulfill(status=200, content_type='text/html', body="""<!doctype html>
                <meta charset="utf-8"><title>Local chat fixture</title>
                <button data-analytics-id="nav.rail.profile" data-slot="sidebar-menu-button"
                  data-sidebar="menu-button">Profile</button><main></main>
                <script>window.actions = [];
                for (const eventName of ['click', 'input', 'submit', 'change']) {
                    document.addEventListener(eventName, () => window.actions.push(eventName), true)
                }</script>""")

        self.page.route('**/*', fixture)
        self.page.goto(URL)

    def observe(self, html):
        self.page.locator('main').evaluate('(root, html) => { root.innerHTML = html }', html)
        before = self.page.content()
        result = sample_composer(self.page)
        self.assertEqual(self.page.content(), before)
        self.assertEqual(self.page.evaluate('window.actions'), [])
        self.assertEqual(self.requests, [URL])
        return result

    def test_same_page_limit_then_normal_disabled_send_without_a_new_day(self):
        for label in ('Batas tercapai', 'Limit reached', 'Batas&nbsp;tercapai', 'Daily limit reached.'):
            with self.subTest(label=label):
                self.assertEqual(self.observe(composer(f'<button disabled>{label}</button>')),
                                 ('LIMIT_REACHED', True))
                self.assertEqual(self.observe(composer())[0], 'READY')

    def test_last_hold_above_mobile_composer_is_independent_of_quota(self):
        self.page.set_viewport_size({'width': 390, 'height': 844})
        history = '''<article data-message-id="last">Kedua timeframe tetap terbaca.
            {"COIN":"HEIUSDT","ARAH":"HOLD","ENTRY":null,"TP":null,"SL":null}
            <button>Analisis Teknikal</button></article>'''
        for badge in (LIMIT, '<button aria-label="Batas tercapai" disabled>!</button>',
                      '<div role="button"><span>Batas tercapai</span></div>'):
            with self.subTest(badge=badge):
                self.assertEqual(self.observe(history + composer(badge)), ('LIMIT_REACHED', True))
                self.assertEqual(self.observe(history + composer()), ('READY', False))

    def test_hidden_mobile_peer_chat_quote_and_unrelated_buttons_are_not_limits(self):
        sidebar = '<aside><button>Limit reached</button></aside>'
        quoted = f'<article data-message-id="old">Batas tercapai {LIMIT}</article>'
        mobile = f'<div style="display:none">{composer(LIMIT)}</div>'
        self.assertEqual(self.observe(sidebar + quoted + mobile + composer())[0], 'READY')
        offscreen = f'<div style="position:fixed;left:-4000px">{composer(LIMIT)}</div>'
        self.assertEqual(self.observe(offscreen + composer())[0], 'READY')
        self.assertEqual(self.observe(f'<div hidden>{composer()}</div>' + composer(LIMIT))[0],
                         'LIMIT_REACHED')

    def test_missing_or_ambiguous_composer_is_not_recovery(self):
        for html in ('<button>Batas tercapai</button>', composer() + composer(LIMIT),
                     composer('<button>Check your subscription</button>'), composer(LIMIT + SEND),
                     composer('<button>Limit reached last week</button>'),
                     composer().replace('<textarea ', '<textarea readonly ')):
            with self.subTest(html=html):
                self.assertEqual(self.observe(html), ('UNVERIFIED', False))

    def test_refresh_never_discards_a_draft_upload_or_in_flight_ui(self):
        for html in (
            composer(LIMIT, draft='Catatan pemilik'),
            composer(LIMIT, preview='<div data-slot="attachment-group"><div data-slot="attachment">1H</div></div>'),
            composer(LIMIT, preview='<div class="mb-2 ml-4">candles.csv</div>'),
            '<div role="dialog" aria-modal="true">Loading</div>' + composer(LIMIT),
            '<div aria-busy="true">Waiting for reply</div>' + composer(LIMIT),
            '<div data-streaming="true">Streaming</div>' + composer(LIMIT),
            '<button><svg class="lucide-square"></svg></button>' + composer(LIMIT),
        ):
            with self.subTest(html=html):
                state, safe_refresh = self.observe(html)
                self.assertIn(state, ('LIMIT_REACHED', 'UNVERIFIED'))
                self.assertIs(safe_refresh, False)

    def test_only_the_known_neurobro_quota_notice_can_be_dismissed(self):
        from agent.native_send_availability import QUOTA_DIALOG_JS
        title = 'Kamu sudah mencapai batas penggunaan hari ini'
        reset = 'Penggunaan akan diatur ulang dalam 2h 20m.'
        def modal(text,button='<button aria-label="Close">Tutup</button>'):
            return ('<div role="dialog" style="position:fixed;inset:10%;background:white">'
                    '<h2>'+text+'</h2><p>'+reset+'</p>'+button+
                    '<a href="/track">Track</a><a href="/feed">Feed</a></div>')
        def show(html):
            self.page.locator('main').evaluate('(r,h) => { r.innerHTML=h }',html)
        root = self.page.locator('html')
        for html in (modal('Verifikasi keamanan'),modal('Pembayaran'),modal(title)+modal(title),
                     '<article data-message-id="last">'+modal(title)+'</article>',
                     modal(title+' login'), modal(title,'<input>'),
                     modal(title)+'<iframe src="about:blank"></iframe>',
                     modal(title).replace(reset,'Apa kabar?')):
            with self.subTest(html=html):
                show(html)
                self.assertFalse(root.evaluate(QUOTA_DIALOG_JS,True))
        self.assertEqual(self.page.evaluate('window.actions'),[])
        show(modal(title))
        self.assertTrue(root.evaluate(QUOTA_DIALOG_JS,False))
        self.assertEqual(self.page.evaluate('window.actions'),[])
        self.assertTrue(root.evaluate(QUOTA_DIALOG_JS,True))
        self.assertEqual(self.page.evaluate('window.actions'),['click'])
        show(modal(title,''))
        self.page.evaluate("""document.querySelector('[role=dialog]').addEventListener(
            'keydown', e => window.actions.push(e.key))""")
        self.assertTrue(root.evaluate(QUOTA_DIALOG_JS,True))
        self.assertEqual(self.page.evaluate('window.actions'),['click','Escape'])
        self.assertEqual(self.requests,[URL])
