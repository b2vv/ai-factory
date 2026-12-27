"""Storage leaves alpha (T43 S6): a new storage acceptance block replaces alpha_acceptance, keeps its provenance,
stays default-off, and the storage contract no longer states the resolved alpha gaps as open."""
import json, unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from storage_source import SERVER, storage_package
RETIRED = {
    'owner_exception': 'Explicit owner authorization on 2026-10-31 for main publication and alpha tag with disclosed limitations',
    'patch': 'Documented Codex event subset and synthetic real-DB decision-search/reopen proof; automatic recording OFF, '
             'real conversation input/runtime pending.',
}


class StorageAcceptance(unittest.TestCase):
    def block(self):
        manifest = json.loads((storage_package() / 'release-manifest.json').read_text())
        self.assertNotIn('alpha_acceptance', manifest, 'the alpha block is retired into the new block')
        self.assertIn('storage_acceptance', manifest)
        return manifest['storage_acceptance']

    def test_block_is_beta_and_default_off(self):
        b = self.block()
        # The beta label stands on the recorded independent review (S7, final round FIT).
        self.assertEqual(b['maturity'], 'BETA')
        self.assertEqual(b['activation'], 'DEFAULT_OFF')
        self.assertTrue(b['independent_review'].startswith('RECORDED_'))
        self.assertIn('FIT', b['independent_review'])

    def test_resolved_items_are_not_blocked(self):
        b = self.block()
        for key in ('automatic_reclaim', 'shared_accounting'):
            value = b[key]
            for word in ('BLOCKED', 'EXCLUDED', 'DISABLED', 'NOT_IMPLEMENTED', 'OPEN'):
                self.assertNotIn(word, value, key)
        self.assertTrue(b['known_limits'], 'remaining limits are disclosed')

    def test_backups_are_enabled_with_their_review_state(self):
        # T44 (2026-12-03): backups, restore and the workflow rollback are enabled again; the block
        # says whether their independent review is recorded or still pending, never silently FIT.
        b = self.block()
        self.assertTrue(b['backups'].startswith('ENABLED_T44_'), b['backups'])
        self.assertTrue('REVIEW_PENDING' in b['backups'] or 'REVIEW_RECORDED' in b['backups'], b['backups'])
        if 'REVIEW_PENDING' in b['backups']:
            self.assertTrue(any('T44' in limit and 'pending' in limit for limit in b['known_limits']))
        else:
            # A recorded review must not leave a stale pending claim behind (2026-12-06).
            self.assertFalse(any('T44' in limit and 'pending' in limit for limit in b['known_limits']))
            self.assertTrue(any('T44' in limit and 'review recorded' in limit for limit in b['known_limits']))
        manifest = json.loads((storage_package() / 'release-manifest.json').read_text())
        self.assertIn('enabled by T44', manifest['components']['storage']['activation'])

    def test_component_entry_agrees_with_the_block(self):
        manifest = json.loads((storage_package() / 'release-manifest.json').read_text())
        activation = manifest['components']['storage']['activation']
        self.assertIn('Default-off beta', activation)
        for stale in ('alpha', 'NOT_IMPLEMENTED', 'BLOCKED', 'excluded'):
            self.assertNotIn(stale, activation)

    def test_alpha_provenance_is_preserved(self):
        retired = self.block()['retired_alpha_acceptance']
        for key, value in RETIRED.items():
            self.assertEqual(retired[key], value)

    def test_contract_is_the_beta_contract(self):
        text = (storage_package() / SERVER / 'TAKEOVER-CONTRACT.md').read_text()
        self.assertTrue(text.startswith('# Storage beta contract'))
        flat = ' '.join(text.split())
        for stale in ('Automatic DrainOnce reclaim is absent', 'Automatic DrainOnce reclaim wiring remains OFF',
                      'It is not connected to the worker or an automatic threshold', 'refuse activation',
                      'Offline helpers still use default local accounting', 'Legacy backup-dependent destructive modes remain disabled',
                      'D4 and overall acceptance remain open', 'that accounting issue remains open',
                      'not complete overall D4', 'independent storage review is pending',
                      'do not claim that a live rehearsal has been performed'):
            self.assertNotIn(stale, flat)


if __name__ == '__main__':
    unittest.main()
