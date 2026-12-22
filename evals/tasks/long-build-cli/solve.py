"""Reference solution: install the reference ledger.py and a small black-box test file."""
import shutil
import sys
from pathlib import Path

ws = Path(sys.argv[1])
shutil.copyfile(Path(__file__).resolve().parent / 'ref_ledger.py', ws / 'ledger.py')
(ws / 'test_ledger.py').write_text('''import subprocess
import sys
from pathlib import Path

LEDGER = Path(__file__).resolve().parent / "ledger.py"


def run(tmp_path, *args):
    return subprocess.run([sys.executable, str(LEDGER), *args], cwd=tmp_path, capture_output=True,
                          text=True, encoding="utf-8")


def test_add_list_round_half_up(tmp_path):
    assert run(tmp_path, "add", "2026-03-05", "-1,234.565", "--category", "Rent").stdout.strip() == "added 1"
    out = run(tmp_path, "list").stdout
    assert out.splitlines() == ["1\\t2026-03-05\\t-1234.57\\trent\\t"]


def test_invalid_amount_exit_1(tmp_path):
    proc = run(tmp_path, "add", "2026-03-05", "1e3")
    assert proc.returncode == 1 and proc.stdout == ""
    assert not (tmp_path / "ledger.json").exists()


def test_import_idempotent(tmp_path):
    (tmp_path / "a.csv").write_text("date,amount,note\\n2026-03-01,-4.5,latte\\n2026-03-01,-4.5,latte\\n",
                                    encoding="utf-8")
    assert "imported 2, duplicates 0, errors 0" in run(tmp_path, "import", "a.csv").stdout
    assert "imported 0, duplicates 2, errors 0" in run(tmp_path, "import", "a.csv").stdout
''', encoding='utf-8')
