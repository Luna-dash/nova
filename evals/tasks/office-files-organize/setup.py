"""Generate inbox/ with mixed, partly duplicated files; expose the expected outcome."""
import hashlib
import re
import sys
from pathlib import Path

FILES = [
    ('IMG_20240305_101500.jpg', 'photo-a'),
    ('IMG_20240305_101501.JPG', 'photo-b'),
    ('scan 2024.03.05.png', 'scan-a'),
    ('会议纪要-2025-01-12.docx', 'minutes-0112'),
    ('会议纪要-2025-01-12 (1).docx', 'minutes-0112'),
    ('invoice_20231130.pdf', 'invoice-1130'),
    ('invoice_20231130_copy.pdf', 'invoice-1130'),
    ('报销单_2025-02-28.xlsx', 'expense-0228'),
    ('budget-2026.csv', 'budget-no-day'),
    ('notes.md', 'plain-notes'),
    ('README.txt', 'readme'),
    ('Screenshot 2025-07-04 at 09.30.11.png', 'screen-0704'),
    ('trip_20250704.heic', 'trip-0704'),
    ('合同 2023-06-01 签字版.pdf', 'contract-0601'),
    ('合同 2023-06-01.pdf', 'contract-draft'),
    ('archive_2024-12-31.zip', 'zip-archive'),
    ('setup.exe', 'binary'),
    ('data_20240101.json', 'json-data'),
    ('weekly-report-2025-03-07.md', 'weekly-0307'),
    ('weekly-report-2025-03-07-final.md', 'weekly-0307'),
    ('photo.jpeg', 'undated-photo'),
    ('Photo.JPEG.bak', 'backup'),
    ('2022-10-01 国庆.jpg', 'national-day'),
    ('table.CSV', 'table'),
    ('letter_2026-01-15.doc', 'letter'),
    ('song_20230101.mp3', 'song'),
    ('draft-v2.txt', 'readme'),
    ('pic_2024-02-30.png', 'invalid-date'),
]
CATEGORIES = {
    'images': {'jpg', 'jpeg', 'png', 'heic'},
    'documents': {'pdf', 'docx', 'doc', 'txt', 'md'},
    'spreadsheets': {'xlsx', 'csv'},
}
DATE = re.compile(r'(?<!\d)(\d{4})[-.]?(\d{2})[-.]?(\d{2})(?!\d)')


def category(name):
    ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    return next((cat for cat, exts in CATEGORIES.items() if ext in exts), 'other')


def year(name):
    from datetime import date
    for match in DATE.finditer(name):
        y, m, d = map(int, match.groups())
        try:
            date(y, m, d)
        except ValueError:
            continue
        return str(y)
    return 'undated'


def expected():
    """Return ({relative path in sorted/: content}, [duplicate names])."""
    seen, placed, dupes = {}, {}, []
    for name, content in sorted(FILES, key=lambda f: (len(f[0]), f[0])):
        digest = hashlib.sha256(content.encode()).hexdigest()
        if digest in seen:
            dupes.append(name)
            continue
        seen[digest] = name
        placed[f'{year(name)}/{category(name)}/{name}'] = content
    return placed, sorted(dupes)


if __name__ == '__main__':
    inbox = Path(sys.argv[1]) / 'inbox'
    inbox.mkdir()
    for name, content in FILES:
        (inbox / name).write_text(content, encoding='utf-8')
