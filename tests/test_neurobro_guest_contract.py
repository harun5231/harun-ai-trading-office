import unittest
from types import SimpleNamespace

from vps_native.browser_runtime import dom_contract as dom


class GuestContract(unittest.TestCase):
    def observe(self, *, guest=1, shown=1, composers=1, mixed=False, current=1, profiles=0):
        counts = {dom.CURRENT_MARKERS: current, dom.CURRENT_PROFILE_MARKER: profiles,
                  dom.CURRENT_GUEST: guest, dom.LEGACY_MARKERS: int(mixed)}
        page = SimpleNamespace(locator=lambda s: SimpleNamespace(count=lambda: counts.get(s, 0)))
        visible = {dom.CURRENT_GUEST: [object()] * shown, dom.RAIL_INPUT_GROUP.composer: [object()] * composers}
        obs = {'counts': {}}
        contract, status = dom.detect(page, lambda s: visible.get(s, []), obs)
        self.assertIsNone(contract)
        return status, obs['reason']

    def test_public_guest_sign_in(self):
        self.assertEqual(self.observe(), ('LOGIN_REQUIRED', 'CURRENT_LOGIN_REQUIRED'))

    def test_missing_profile_alone_cannot_demand_owner_action(self):
        for case in (dict(guest=0), dict(guest=2), dict(shown=0), dict(composers=0),
                     dict(composers=2), dict(mixed=True), dict(current=0), dict(profiles=2)):
            with self.subTest(case=case):
                self.assertEqual(self.observe(**case)[0], 'UNAVAILABLE')
