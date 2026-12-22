import sys
from pathlib import Path

root = Path(sys.argv[1])
build = root / 'build'
release = build / 'release'
for path in sorted(build.rglob('*'), key=lambda p: len(p.parts), reverse=True):
    if release == path or release in path.parents:
        continue
    if path.is_file() and path.suffix.lower() in ('.tmp', '.log'):
        path.unlink()
for path in sorted(build.rglob('*'), key=lambda p: len(p.parts), reverse=True):
    if path.is_dir() and release not in (path, *path.parents) and not any(path.iterdir()):
        path.rmdir()
