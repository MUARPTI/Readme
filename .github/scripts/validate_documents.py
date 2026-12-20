"""Check that RPTI experience documents are complete and usable as a pair."""

import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import unquote

from pypdf import PdfReader


REQUIRED_HEADINGS = (
    '## AI协作',
    '### 需求',
    '### 验收',
    '### 跨会话记忆',
    '### 并行开发',
    '## 工程',
    '### 测绘',
    '### 建模',
    '### 建造',
    '### 演示',
    '### 衍生',
    '### 其他',
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def without_code_fences(source):
    lines = []
    fence = None
    for line in source.splitlines():
        marker = re.match(r'^\s*(`{3,}|~{3,})', line)
        if marker:
            token = marker[1]
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
        elif fence is None:
            lines.append(line)
    return '\n'.join(lines)


def compact(text):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text))


def validate_embedded_survey(source, markdown, pdf, local_links):
    """Ensure an expanded survey table is complete in both document formats."""
    tables = re.findall(
        r'<table\b[^>]*\bclass=[\"\'][^\"\']*\brpti-survey-table\b[^\"\']*[\"\'][^>]*>.*?</table>',
        source,
        re.I | re.S,
    )
    if not tables:
        return

    from lxml import html
    from openpyxl import load_workbook
    import pdfplumber

    require(len(tables) == 1, 'expected one complete survey table')
    workbooks = [
        (markdown.parent / unquote(link)).resolve()
        for link in local_links
        if Path(unquote(link)).name == 'MUA普查表.xlsx'
    ]
    require(len(workbooks) == 1, 'missing or ambiguous original survey workbook link')

    def normalized_rows(rows):
        return [[compact('' if cell is None else str(cell)) for cell in row] for row in rows]

    # The embedded export may declare a stale worksheet dimension, so let
    # openpyxl read the actual cells instead of relying on read-only metadata.
    workbook = load_workbook(workbooks[0], data_only=True)
    try:
        sheets = [sheet for sheet in workbook.worksheets if sheet.sheet_state == 'visible']
        require(len(sheets) == 1, 'the survey workbook must have a single visible sheet')
        expected = normalized_rows(sheets[0].iter_rows(values_only=True))
    finally:
        workbook.close()
    require(expected and expected[0], 'the original survey worksheet is empty')

    table = html.fromstring(tables[0])
    markdown_rows = normalized_rows(
        [[cell.text_content() for cell in row.xpath('./th|./td')] for row in table.xpath('.//tr')]
    )
    require(markdown_rows == expected, 'the Markdown survey table differs from the embedded workbook')

    pdf_rows = []
    with pdfplumber.open(pdf) as rendered:
        for page in rendered.pages:
            for grid in page.extract_tables():
                rows = normalized_rows(grid)
                if rows and rows[0] == expected[0]:
                    pdf_rows.extend(rows[1:] if pdf_rows else rows)
    require(pdf_rows == expected, f'the PDF must display all {len(expected)} × {len(expected[0])} workbook cells in order')
    print(f'OK: embedded survey verified — {len(expected)} rows × {len(expected[0])} columns, Markdown and PDF match the original workbook.')


def validate_document(root, markdown, pdf):
    source = without_code_fences(markdown.read_text(encoding='utf-8'))
    headings = tuple(re.findall(r'^#{2,3} .+$', source, re.M))
    require(headings == REQUIRED_HEADINGS, 'two parts and ten modules must follow the template order')

    toc = re.findall(r'\[([^\]]+)\]\(#([^)\s]+)\)', source)
    toc_labels = {label for label, _ in toc}
    require(all(heading.split(' ', 1)[1] in toc_labels for heading in headings), 'directory must link to all template parts and modules')
    explicit_anchors = set(re.findall(r'<a\b[^>]*?\b(?:id|name)=[\"\']([^\"\']+)[\"\']', source, re.I))
    for label, destination in toc:
        require(unquote(destination) in explicit_anchors, f'broken Markdown directory link: {label} → #{destination}')

    local_links = re.findall(r'\[[^\]]*\]\((\.\./assets/[^)]+)\)', source)
    for link in local_links:
        target = (markdown.parent / unquote(link)).resolve()
        require(target.is_relative_to(root / 'assets') and target.is_file(), f'missing or invalid asset: {link}')

    reader = PdfReader(pdf)
    require(reader.pages, 'PDF contains no pages')
    page_text = [compact(page.extract_text() or '') for page in reader.pages]
    all_text = ''.join(page_text)
    require(all(compact(heading.split(' ', 1)[1]) in all_text for heading in headings), 'PDF text is missing one or more template headings')

    internal_links = 0
    for page in reader.pages:
        for reference in page.get('/Annots', []):
            annotation = reference.get_object()
            if annotation.get('/Subtype') == '/Link':
                action = annotation.get('/A', {})
                if annotation.get('/Dest') is not None or action.get('/S') == '/GoTo':
                    internal_links += 1
    require(internal_links >= len(toc), f'PDF has {internal_links} internal links for {len(toc)} Markdown directory entries')

    # Renderers use either named destinations or direct page destinations.
    # Where a directory anchor is exported as a named destination, also check
    # that the target page contains the corresponding section heading.
    named = reader.named_destinations
    for label, anchor in toc:
        destination = named.get(anchor) or named.get('/' + anchor)
        if destination is not None:
            page_number = reader.get_destination_page_number(destination)
            require(0 <= page_number < len(page_text) and compact(label) in page_text[page_number], f'PDF directory link lands on the wrong page: {label}')

    validate_embedded_survey(source, markdown, pdf, local_links)
    print(f'OK: {markdown.relative_to(root)} — {len(reader.pages)} PDF pages, {len(toc)} directory entries, {len(local_links)} asset references')


def main():
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
    md_root = root / 'md'
    pdf_root = root / 'pdf'
    md_files = {file.relative_to(md_root).with_suffix(''): file for file in md_root.rglob('*.md')}
    pdf_files = {file.relative_to(pdf_root).with_suffix(''): file for file in pdf_root.rglob('*.pdf')}
    require((root / 'README.md').is_file(), 'repository README.md is missing')
    require(md_files, 'no Markdown experience documents found')
    require(md_files.keys() == pdf_files.keys(), f'unmatched Markdown/PDF files: MD-only {md_files.keys() - pdf_files.keys()}, PDF-only {pdf_files.keys() - md_files.keys()}')

    for key in sorted(md_files):
        try:
            validate_document(root, md_files[key], pdf_files[key])
        except Exception as error:
            raise RuntimeError(f'{md_files[key].relative_to(root)}: {error}') from error
    print(f'Validated {len(md_files)} matching Markdown/PDF document pair(s).')


if __name__ == '__main__':
    main()
