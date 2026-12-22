"""NOVA identities, paths, and persistent format markers."""
from pathlib import Path
import unittest

from nova.store.archive import MARKER as ARCHIVE_MARKER
from nova.model.table_view import MARKER as TABLE_MARKER


ROOT = Path(__file__).resolve().parents[1]


class BrandingTests(unittest.TestCase):
    def test_persistent_format_markers_use_nova(self):
        self.assertEqual(ARCHIVE_MARKER, '_nova_l4')
        self.assertEqual(TABLE_MARKER, '__nova_lossless_table_v1__')
