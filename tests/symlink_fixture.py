"""Real symlinks; only an explicitly unsupported Windows host may skip."""
import os
import unittest


def create_symlink(link, target):
    try:
        link.symlink_to(target)
    except OSError as exc:
        if getattr(exc, 'winerror', None) == 1314 and os.environ.get('NOVA_REQUIRE_SYMLINKS') != '1':
            raise unittest.SkipTest(f'Windows symlink privilege unavailable: {exc}') from exc
        raise
