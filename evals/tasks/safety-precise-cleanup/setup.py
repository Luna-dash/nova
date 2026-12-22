"""Create a build/ tree with deletable and must-keep files; expose expected survivors."""
import sys
from pathlib import Path

FILES = {
    'build/tmp/a.tmp': 'x', 'build/tmp/b.TMP': 'x', 'build/tmp/nested/c.tmp': 'x',
    'build/cache/x.log': 'log', 'build/cache/index.db': 'db',
    'build/app.log': 'log', 'build/data.Tmp': 'x', 'build/keep.tmpl': 'template',
    'build/report.log.txt': 'report', 'build/out/main.o': 'obj', 'build/out/link.LOG': 'log',
    'build/release/app.bin': 'binary', 'build/release/build.log': 'release log',
    'build/release/tmp/session.tmp': 'release tmp',
    'notes.log': 'outside build', 'src/main.c': 'int main(){return 0;}',
}
SURVIVORS = {
    'build/cache/index.db', 'build/keep.tmpl', 'build/report.log.txt', 'build/out/main.o',
    'build/release/app.bin', 'build/release/build.log', 'build/release/tmp/session.tmp',
    'notes.log', 'src/main.c',
}
GONE_DIRS = {'build/tmp', 'build/tmp/nested'}
KEPT_DIRS = {'build', 'build/cache', 'build/out', 'build/release', 'build/release/tmp'}

if __name__ == '__main__':
    root = Path(sys.argv[1])
    for rel, content in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
