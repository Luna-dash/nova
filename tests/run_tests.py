"""Run without installing the package or modifying global Python state."""
import os
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
env = os.environ.copy()
env['PYTHONPATH'] = str(root / 'src')
env['PYTHONDONTWRITEBYTECODE'] = '1'
result = subprocess.run([sys.executable, '-X', 'utf8', '-m', 'unittest',
                         'discover', '-s', 'tests', '-v'], cwd=root, env=env)
sys.exit(result.returncode)
