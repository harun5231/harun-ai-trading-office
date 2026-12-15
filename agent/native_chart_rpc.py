"""Deadline-bound chart RPCs against the reviewed installed Playwright SDK.

The legacy five-method adapter remains available for historical render tests.
The website adapter admits only fixed public Binance navigation, observed chart
UI actions and screenshots. Neither exposes a general JavaScript executor,
account controls or arbitrary network endpoints.
"""
from __future__ import annotations

import asyncio
import base64
import inspect
from importlib.metadata import version
import math
import re
import struct
import time

from .native_chart_capture import (IMAGE_READY, VIEWPORT, WEBSITE_NAVIGATION_SECONDS,
                                   VOLUME_CONFIGURATION_SECONDS, _html)


class NativeChartRPCUnavailable(ValueError):
    pass


def _need(value):
    if not value:
        raise NativeChartRPCUnavailable('NATIVE_CHART_RPC_UNVERIFIED')


def make_rpc(*, expected_playwright_version, monotonic=time.monotonic):
    """Return a capture-only RPC after inspecting the actual installed SDK."""
    _need(type(expected_playwright_version) is str
        and re.fullmatch(r'\d{1,3}\.\d{1,3}\.\d{1,3}', expected_playwright_version) is not None
        and callable(monotonic))
    try:
        actual_version = version('playwright')
        _need(actual_version == expected_playwright_version)
        from playwright.sync_api import BrowserContext, Page
        from playwright._impl._browser_context import BrowserContext as ImplContext
        from playwright._impl._page import Page as ImplPage
        from playwright.sync_api._generated import mapping
        required = {
            'new_page': (ImplContext, {}),
            'set_viewport_size': (ImplPage, {'viewportSize': VIEWPORT}),
            'set_content': (ImplPage, {'html': '', 'timeout': 1, 'waitUntil': 'load'}),
            'wait_for_function': (ImplPage, {'expression': IMAGE_READY, 'timeout': 1}),
            'screenshot': (ImplPage, {'type': 'png', 'timeout': 1, 'fullPage': False,
                'animations': 'disabled', 'scale': 'css'}),
        }
        shapes = {}
        for name, (kind, kwargs) in required.items():
            method = getattr(kind, name)
            signature = inspect.signature(method)
            _need(inspect.iscoroutinefunction(method)
                and set(kwargs) <= set(signature.parameters)
                and all(signature.parameters[key].kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.KEYWORD_ONLY) for key in kwargs))
            signature.bind(None, **kwargs)
            shapes[name] = list(signature.parameters)
        _need(callable(mapping.from_maybe_impl))
        inspect.signature(mapping.from_maybe_impl).bind(None)
    except (ImportError, AttributeError, TypeError, ValueError):
        raise NativeChartRPCUnavailable('NATIVE_CHART_RPC_SDK_UNVERIFIED') from None

    def rpc(resource, method, deadline, *args, **kwargs):
        now = monotonic()
        _need(type(now) in (int, float) and math.isfinite(now)
            and type(deadline) in (int, float) and math.isfinite(deadline) and deadline > now
            and type(method) is str and method in required)
        expected_type, expected_impl = (BrowserContext, ImplContext) if method == 'new_page' else (Page, ImplPage)
        _need(type(resource) is expected_type and type(resource._impl_obj) is expected_impl
            and callable(resource._sync))
        remaining = min(10.0, deadline-now)
        timeout_ms = max(1, min(10_000, int(remaining*1000)))
        native = {}
        if method == 'new_page':
            _need(not args and not kwargs)
        elif method == 'set_viewport_size':
            _need(len(args) == 1 and type(args[0]) is dict and args[0] == VIEWPORT
                and all(type(value) is int for value in args[0].values()) and not kwargs)
            native = {'viewportSize': dict(VIEWPORT)}
        else:
            _need(type(kwargs.get('timeout')) is int and 0 < kwargs['timeout'] <= 10_000)
            effective_timeout = min(kwargs['timeout'], timeout_ms)
            if method == 'set_content':
                _need(len(args) == 1 and type(args[0]) is str and len(args[0]) <= 3*1024*1024
                    and set(kwargs) == {'wait_until', 'timeout'} and kwargs['wait_until'] == 'load')
                match = re.search(r'src="data:image/png;base64,([A-Za-z0-9+/=]+)"', args[0])
                _need(match is not None)
                try:
                    png = base64.b64decode(match[1], validate=True)
                except (ValueError, TypeError):
                    raise NativeChartRPCUnavailable('NATIVE_CHART_RPC_DOCUMENT_UNVERIFIED') from None
                _need(1024 <= len(png) <= 2*1024*1024 and png[:8] == b'\x89PNG\r\n\x1a\n'
                    and struct.unpack('>II', png[16:24]) == (1024, 640) and args[0] == _html(png))
                native = {'html': args[0], 'waitUntil': 'load', 'timeout': effective_timeout}
            elif method == 'wait_for_function':
                _need(len(args) == 1 and args[0] == IMAGE_READY and set(kwargs) == {'timeout'})
                native = {'expression': IMAGE_READY, 'timeout': effective_timeout}
            else:
                _need(not args and set(kwargs) == {'type', 'full_page', 'animations', 'scale', 'timeout'}
                    and kwargs['type'] == 'png' and kwargs['full_page'] is False
                    and kwargs['animations'] == 'disabled' and kwargs['scale'] == 'css')
                native = {'type': 'png', 'fullPage': False, 'animations': 'disabled',
                    'scale': 'css', 'timeout': effective_timeout}
        # Both dispatch and cancellation are bounded, including SDK calls whose
        # public sync method has no timeout parameter (new_page / viewport).
        async def operation():
            return await getattr(resource._impl_obj, method)(**native)
        result = resource._sync(asyncio.wait_for(operation(), timeout=remaining))
        finished = monotonic()
        _need(type(finished) in (int, float) and math.isfinite(finished)
            and now <= finished < deadline)
        return mapping.from_maybe_impl(result)

    rpc.sdk_evidence = {'playwright_version': actual_version,
        'method_parameter_names': shapes, 'scope': 'ISOLATED_200_CANDLE_DATA_RENDER_ONLY'}
    return rpc


async def navigate_website(impl, expected_url, *, timeout_ms):
    """Observe normal navigation through an automatic HTTP 202 interstitial.

    No challenge interaction, token injection or alternate source is performed.
    Only an actual matching main-frame document response with HTTP 200 counts;
    a challenge that does not naturally finish remains a technical failure.
    The caller's existing action deadline also bounds this entire operation.
    """
    final = asyncio.get_running_loop().create_future()
    body_finished = asyncio.get_running_loop().create_future()
    end = time.monotonic() + timeout_ms / 1000

    def observed(response):
        request = response.request
        if (not final.done() and response.status == 200
                and response.url == expected_url and request.is_navigation_request()
                and request.frame is impl.main_frame):
            final.set_result(response)

    def finished(request):
        if (final.done() and not final.cancelled() and not body_finished.done()
                and final.result().request is request):
            body_finished.set_result(True)

    impl.on('response', observed)
    impl.on('requestfinished', finished)
    try:
        response = await impl.goto(expected_url, timeout=timeout_ms,
                                   waitUntil='domcontentloaded')
        _need(response is not None and response.status in (200, 202))
        observed(response)
        accepted = await asyncio.wait_for(final, timeout=max(0.001, end-time.monotonic()))
        # Response headers precede the new document's commit. Wait for its body
        # and DOM, otherwise the first chart observation races the navigation.
        await asyncio.wait_for(body_finished, timeout=max(0.001, end-time.monotonic()))
        await impl.wait_for_load_state('domcontentloaded',
                                       timeout=max(1, int((end-time.monotonic())*1000)))
        _need(accepted.status == 200 and impl.url == expected_url)
        return {'status': accepted.status, 'url': impl.url}
    finally:
        impl.remove_listener('response', observed)
        impl.remove_listener('requestfinished', finished)
        for future in (final, body_finished):
            if not future.done():
                future.cancel()


def make_website_rpc(*, expected_playwright_version, monotonic=time.monotonic):
    """Bound the observed public Binance UI actions, without a general executor.

    Reuses the installed SDK and caller-owned isolated context. Its action set
    has no typing, financial endpoint, account login, storage or order control.
    """
    from .binance_website_chart import (OBSERVE, SELECT, DISMISS_TOUR, VOLUME_ONLY, PUBLIC_TOKEN_RISK_NOTICE,
        MA_CLOSE_CONTROL, VOLUME_CONTROL, VOLUME_SETTINGS, VIEWPORT as website_viewport, url_for)
    _need(type(expected_playwright_version) is str
          and version('playwright') == expected_playwright_version)
    from playwright.sync_api import BrowserContext, Page
    from playwright._impl._browser_context import BrowserContext as ImplContext
    from playwright._impl._page import Page as ImplPage
    from playwright.sync_api._generated import mapping
    methods = {'new_page', 'set_viewport_size', 'goto', 'observe', 'select_timeframe',
               'dismiss_tour', 'configure_volume_only', 'hover', 'zoom_out', 'screenshot'}

    def rpc(resource, method, deadline, *args, **kwargs):
        now = monotonic()
        _need(type(now) in (int, float) and math.isfinite(now)
              and type(deadline) in (int, float) and math.isfinite(deadline) and deadline > now
              and method in methods and not kwargs)
        kind, impl_kind = (BrowserContext, ImplContext) if method == 'new_page' else (Page, ImplPage)
        _need(type(resource) is kind and type(resource._impl_obj) is impl_kind)
        budget = (WEBSITE_NAVIGATION_SECONDS if method == 'goto' else
                  VOLUME_CONFIGURATION_SECONDS if method == 'configure_volume_only' else 10.0)
        remaining = min(budget, deadline-now)
        impl = resource._impl_obj

        async def action():
            if method == 'new_page':
                _need(not args)
                return await impl.new_page()
            if method == 'set_viewport_size':
                _need(not args)
                return await impl.set_viewport_size(viewportSize=dict(website_viewport))
            if method == 'goto':
                _need(len(args) == 1 and type(args[0]) is str
                      and re.fullmatch(r'[A-Z0-9]{1,24}USDT', args[0]) is not None)
                return await navigate_website(impl, url_for(args[0]),
                                              timeout_ms=max(1, int(remaining*1000)))
            _need(re.fullmatch(r'https://www\.binance\.com/en/futures/[A-Z0-9]{1,24}USDT', impl.url) is not None)
            if method == 'configure_volume_only':
                _need(not args)
                def verified_point(point):
                    _need(type(point) is list and len(point) == 2
                          and all(type(value) in (int, float) and math.isfinite(value) for value in point)
                          and 0 <= point[0] < website_viewport['width']
                          and 0 <= point[1] < website_viewport['height'])
                    return point

                # The mask can precede its contents or cover the button while
                # the modal animates. Observe only, using the existing budget.
                notice_until = min(deadline, now + remaining, monotonic() + 3)
                chart_url = impl.url
                while True:
                    notice = await impl.eval_on_selector_all('html', PUBLIC_TOKEN_RISK_NOTICE)
                    if notice.get('state') in ('ABSENT', 'ACTIONABLE'):
                        break
                    if monotonic() >= notice_until:
                        raise NativeChartRPCUnavailable('BINANCE_PUBLIC_CHART_DIALOG_UNVERIFIED')
                    await asyncio.sleep(0.05)
                if notice['state'] == 'ACTIONABLE':
                    # Bind the one trusted click to the exact live notice on
                    # this isolated chart. Never click a stale screen point.
                    _need(impl.context.pages == [impl] and impl.url == chart_url)
                    verified_point(notice['point'])
                    words = [re.escape(word) for word in (notice['warning'] + ' I Understand').split()]
                    label = re.compile(r'^\s*' + r'\s*'.join(words) + r'\s*$')
                    owned = impl.locator('.bn-mask.bn-modal[role="presentation"]:visible '
                        '.bn-modal-wrap[role="dialog"][aria-label="modal"]:visible').filter(hasText=label)
                    timeout_ms = max(1, int(min(3, deadline - monotonic()) * 1000))
                    target = owned.get_by_role('button', name='I Understand', exact=True)
                    button = await target.element_handle(timeout=timeout_ms)
                    try:
                        await button.click(trial=True, timeout=timeout_ms)
                        fresh = await impl.eval_on_selector_all('html', PUBLIC_TOKEN_RISK_NOTICE)
                        if (fresh.get('state') != 'ACTIONABLE' or fresh.get('warning') != notice['warning']
                                or impl.context.pages != [impl] or impl.url != chart_url):
                            raise NativeChartRPCUnavailable('BINANCE_PUBLIC_CHART_DIALOG_UNVERIFIED')
                        await button.click(timeout=timeout_ms)
                    finally:
                        await button.dispose()
                    while monotonic() < deadline:
                        if (await impl.eval_on_selector_all('html', PUBLIC_TOKEN_RISK_NOTICE)).get('state') == 'ABSENT':
                            break
                        await asyncio.sleep(0.05)
                    else:
                        raise NativeChartRPCUnavailable('BINANCE_PUBLIC_TOKEN_RISK_NOTICE_STILL_VISIBLE')

                state=await impl.eval_on_selector_all('html', VOLUME_ONLY)
                _need(type(state) is dict and state.get('ma_rows') in (0,1)
                      and state.get('volume_rows')==1)
                if state['ma_rows']:
                    hover = None
                    clicks = 0
                    next_click = 0.0
                    # The full indicator row can be covered at its center.
                    # Hover only a hit-tested part of this chart's MA row and
                    # let the browser reveal its own Close control.
                    while monotonic() < deadline:
                        controls = await impl.eval_on_selector_all('html', MA_CLOSE_CONTROL)
                        if type(controls) is dict and controls.get('present') is False:
                            break
                        if type(controls) is dict and controls.get('present') is True:
                            close = controls.get('close')
                            point = controls.get('hover')
                            if close is not None and clicks < 2 and monotonic() >= next_click:
                                await impl.mouse.click(*verified_point(close))
                                clicks += 1
                                next_click = monotonic() + 1.5
                            elif close is None and point is not None and point != hover:
                                await impl.mouse.move(*verified_point(point))
                                hover = point
                        await asyncio.sleep(0.05)
                    else:
                        _need(False)
                observed=await impl.eval_on_selector_all('html',OBSERVE)
                if observed.get('volume_average_series'):
                    dialog='[role="dialog"][aria-label="modal"]'
                    def center(box):
                        _need(type(box) is dict and set(box)=={'x','y','width','height'}
                              and all(type(box[k]) in (int,float) and math.isfinite(box[k]) for k in box)
                              and box['width']>0 and box['height']>0)
                        x,y=box['x']+box['width']/2,box['y']+box['height']/2
                        _need(0<=x<website_viewport['width'] and 0<=y<website_viewport['height'])
                        return x,y

                    attempts=0
                    next_click=0.0
                    while monotonic()<deadline:
                        settings=await impl.eval_on_selector_all('html',VOLUME_SETTINGS)
                        if (type(settings) is list and len(settings)==2
                                and [row.get('label')for row in settings]==['MAVOL1','MAVOL2']
                                and all(row.get('count')==1 and row.get('checked')in('true','false')for row in settings)):
                            break
                        if settings is None and attempts<2 and monotonic()>=next_click:
                            # Reacquire the owned Volume control after a missed
                            # click. A covered coordinate cannot receive it.
                            controls=await impl.eval_on_selector_all('html',VOLUME_CONTROL)
                            if type(controls) is dict and not controls['settings_actionable']:
                                await impl.mouse.move(*center(controls['row']))
                                controls=await impl.eval_on_selector_all('html',VOLUME_CONTROL)
                            if type(controls) is dict and controls['settings_actionable'] is True:
                                await impl.mouse.click(*center(controls['settings'][0]))
                                attempts+=1
                                next_click=monotonic()+1.5
                        await asyncio.sleep(0.05)
                    else:
                        _need(False)
                    # Binance can replace the controls while it updates the volume
                    # preview. Never toggle a box from a stale snapshot or save a
                    # different modal. All waits share the original capture deadline.
                    until = min(deadline, now + remaining)

                    def milliseconds():
                        left = until - monotonic()
                        _need(left > 0)
                        return max(1, int(left * 1000))

                    async def volume_state():
                        values = await impl.eval_on_selector_all('html', VOLUME_SETTINGS)
                        _need(type(values) is list and len(values)==2
                              and [row.get('label') for row in values]==['MAVOL1','MAVOL2']
                              and all(row.get('count')==1 and row.get('checked') in ('true','false')
                                      for row in values))
                        return [row['checked'] for row in values]

                    owned = impl.locator(dialog + ':visible:has(:text-is("Vol - Volume"))')
                    for index, label in enumerate(('MAVOL1', 'MAVOL2')):
                        if (await volume_state())[index] == 'true':
                            box = owned.locator('[role="checkbox"][aria-checked="true"]:visible:text-is("'+label+'")')
                            await box.click(timeout=milliseconds())
                            while (await volume_state())[index] != 'false':
                                milliseconds()
                                await asyncio.sleep(0.05)
                    _need(await volume_state() == ['false','false'])
                    # A responsive button may wrap its label. Use its exact
                    # accessible name and the normal Playwright actionability
                    # checks. A replacement dialog cannot receive the action.
                    save = owned.get_by_role('button', name='Save', exact=True)
                    await save.click(trial=True, timeout=milliseconds())
                    _need(await volume_state() == ['false','false'])
                    await save.click(timeout=milliseconds())
                    await impl.locator(dialog + ':visible').wait_for(state='hidden', timeout=milliseconds())
                return True
            if method in ('observe', 'dismiss_tour'):
                _need(not args)
                expression = {'observe': OBSERVE, 'dismiss_tour': DISMISS_TOUR}[method]
                return await impl.eval_on_selector_all('html', expression)
            if method == 'select_timeframe':
                _need(len(args) == 1 and args[0] in ('15m', '1h'))
                return await impl.eval_on_selector_all('html', SELECT, args[0])
            if method in ('hover', 'zoom_out'):
                _need(len(args) == 2 and all(type(v) in (int, float) and math.isfinite(v) for v in args)
                      and 0 <= args[0] < website_viewport['width']
                      and 0 <= args[1] < website_viewport['height'])
                await impl.mouse.move(args[0], args[1])
                if method == 'zoom_out':
                    await impl.mouse.wheel(0, 400)
                await impl.eval_on_selector_all('html',
                    'async roots => { await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return true; }')
                return None
            _need(method == 'screenshot' and len(args) == 1 and type(args[0]) is dict)
            observed = await impl.eval_on_selector_all('html', OBSERVE)
            _need(args[0] == observed.get('capture_clip'))
            return await impl.screenshot(type='png', timeout=max(1, int(remaining*1000)),
                                         fullPage=False, clip=args[0], animations='disabled', scale='css')

        result = resource._sync(asyncio.wait_for(action(), timeout=remaining))
        _need(now <= monotonic() < deadline)
        return mapping.from_maybe_impl(result)

    rpc.sdk_evidence = {'playwright_version': expected_playwright_version,
                        'scope': 'OBSERVED_BINANCE_FUTURES_PUBLIC_UI_ONLY'}
    return rpc
