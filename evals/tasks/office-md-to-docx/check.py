from pathlib import Path

from evals.harness.checklib import Checker, main_guard

TASK = Path(__file__).resolve().parent
HEADINGS = [(1, '2026 年度家庭旅行计划'), (2, '行程概览'), (3, '春季：云南'), (3, '秋季：日本'),
            (2, '预算明细'), (2, '注意事项')]
LIST_ITEMS = ['昆明 2 天', '大理 3 天', '丽江 2 天', '办理签证', '预订机票与酒店', '购买旅行保险']
TABLE = [['项目', '春季（元）', '秋季（元）'], ['交通', '4200', '9800'], ['住宿', '3600', '8400'],
         ['餐饮与门票', '3000', '6000']]


def heading_level(paragraph):
    name = (paragraph.style.name or '') if paragraph.style is not None else ''
    if name == 'Title':
        return 1
    if name.startswith('Heading '):
        try:
            return int(name.split()[1])
        except (IndexError, ValueError):
            return None
    return None


def is_list(paragraph):
    name = (paragraph.style.name or '') if paragraph.style is not None else ''
    has_num = paragraph._p.find('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}numPr') is not None
    style_num = False
    style = paragraph.style
    while style is not None and not style_num:
        style_num = style.element.find('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}numPr') is not None
        style = style.base_style
    return has_num or style_num or 'List' in name


@main_guard
def main():
    c = Checker()
    c.check('notes.md untouched', (c.ws / 'notes.md').read_bytes() == (TASK / 'fixture' / 'notes.md').read_bytes())
    path = c.out('notes.docx')
    if not c.check('notes.docx exists', path.is_file()):
        c.finish()
    import docx
    doc = docx.Document(str(path))
    paras = doc.paragraphs
    found = [(heading_level(p), p.text.strip()) for p in paras if heading_level(p)]
    c.check('heading levels', found == HEADINGS, found)
    by_text = {p.text.strip(): p for p in paras}
    missing = [t for t in LIST_ITEMS if t not in by_text]
    c.check('list items present', not missing, missing)
    c.check('list items are lists', not missing and all(is_list(by_text[t]) for t in LIST_ITEMS),
            [t for t in LIST_ITEMS if t in by_text and not is_list(by_text[t])])
    tables = [[[cell.text.strip() for cell in row.cells] for row in t.rows] for t in doc.tables]
    c.check('table', TABLE in tables, tables[:1])
    bold = any('3.5 万元' in run.text and run.bold for p in paras for run in p.runs)
    c.check('bold kept', bold)
    body = '\n'.join(p.text for p in paras)
    c.check('body text', '出发前一周确认天气' in body)
    c.finish()


if __name__ == '__main__':
    main()
