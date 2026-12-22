import sys
from pathlib import Path

# Always test the in-repo package, never an installed copy.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
