"""CI drift gate: ensures desktop/src/generated/bridgeContract.ts matches Python BridgeRegistry."""
from __future__ import annotations

import unittest

from nova.bridge.codegen import default_output_path, render_typescript_contract


class BridgeContractDriftTests(unittest.TestCase):
    def test_generated_typescript_contract_is_up_to_date(self):
        path = default_output_path()
        self.assertTrue(
            path.is_file(),
            f'Missing {path}; run `python -m nova.bridge.codegen`.',
        )
        disk = path.read_text(encoding='utf-8').replace('\r\n', '\n')
        expected = render_typescript_contract()
        self.assertEqual(
            disk,
            expected,
            'desktop/src/generated/bridgeContract.ts drifted from Python OpSpecs; '
            'run `python -m nova.bridge.codegen`.',
        )


if __name__ == '__main__':
    unittest.main()
