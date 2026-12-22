"""Symlink fixtures fail closed unless Windows explicitly lacks privilege."""
from pathlib import Path
import unittest
from unittest.mock import patch

from symlink_fixture import create_symlink


class SymlinkFixtureTests(unittest.TestCase):
    def privilege_error(self):
        error = OSError('missing symlink privilege')
        error.winerror = 1314
        return error

    def test_success_creates_real_link_without_substitution(self):
        link, target = Path('link'), Path('target')
        with patch.object(Path, 'symlink_to') as create:
            create_symlink(link, target)
        create.assert_called_once_with(target)

    def test_only_missing_windows_privilege_can_skip(self):
        with patch.dict('os.environ', {}, clear=True):
            with patch.object(Path, 'symlink_to', side_effect=self.privilege_error()):
                with self.assertRaises(unittest.SkipTest):
                    create_symlink(Path('link'), Path('target'))

    def test_required_mode_never_skips_missing_privilege(self):
        with patch.dict('os.environ', {'NOVA_REQUIRE_SYMLINKS': '1'}):
            with patch.object(Path, 'symlink_to', side_effect=self.privilege_error()):
                with self.assertRaises(OSError):
                    create_symlink(Path('link'), Path('target'))

    def test_unexpected_os_error_is_not_hidden(self):
        with patch.dict('os.environ', {}, clear=True):
            with patch.object(Path, 'symlink_to', side_effect=OSError('unexpected failure')):
                with self.assertRaises(OSError):
                    create_symlink(Path('link'), Path('target'))
