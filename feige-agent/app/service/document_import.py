"""Local, inert document extraction. Every result is a candidate, never live knowledge."""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import re
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import PurePosixPath

MAX_BYTES = 5_000_000
MAX_TEXT = 500_000
MAX_ITEMS = 500
MAX_ANSWER = 20_000
EXTENSIONS = {'.docx', '.xlsx', '.xls', '.pdf', '.html', '.htm', '.txt'}
QUESTION_HEADERS = {'问题', '常见问题', '问', '问法', 'question', 'q', '客户问题', '顾客问题', '咨询问题'}
ANSWER_HEADERS = {'答案', '回答', '答', '话术', '回复', '客服回复', '参考答案', 'answer', 'a'}
CATALOG_HEADERS = {
    'title': {'商品名称', '商品标题', '品名', '商品名', 'title'},
    'product_id': {'商品id', '商品编号', '商品编码', '货号', 'product_id'},
    'price': {'售价', '价格', '销售价', '单价', 'price'},
    'stock': {'库存', '库存数量', '可售库存', 'stock'},
}


def clean(text):
    return ('' if text is None else str(text)).replace('\x00', '').strip()


def decode_text(raw):
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        return raw.decode('utf-16')
    for encoding in ('utf-8-sig', 'gb18030'):
        try:
            value = raw.decode(encoding)
            if '\x00' in value:
                break
            return value
        except UnicodeError:
            continue
    raise ValueError('无法识别文字编码，请另存为 UTF-8 文本后再导入')


def check_archive(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        if len(entries) > 3000 or sum(item.file_size for item in entries) > 50_000_000:
            raise ValueError('文档解压后的内容过大，请拆分后导入')
        if any(item.flag_bits & 1 for item in entries):
            raise ValueError('不支持加密文档，请另存为未加密文件')
        if any(PurePosixPath(item.filename).suffix.lower() in {'.bin', '.vba'} and 'vba' in item.filename.lower() for item in entries):
            raise ValueError('文档包含宏，请另存为不含宏的文件')
        for item in entries:
            if item.filename.lower().endswith(('.xml', '.rels')):
                content = archive.read(item)
                # Check before an Office parser sees any XML; do not resolve entities.
                normalized = content.replace(b'\x00', b'').upper()
                if b'<!DOCTYPE' in normalized or b'<!ENTITY' in normalized:
                    raise ValueError('文档包含不支持的 XML 声明，请重新另存后导入')


class Candidates:
    def __init__(self, name):
        self.name, self.entries, self.warnings = name, [], []
        self.products = []
        self.characters = 0

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def add(self, question, answer, location, generated=False):
        question, answer = clean(question), clean(answer)
        if not question or not answer:
            raise ValueError(f'{location} 的问题或答案为空，请补齐后导入')
        if len(question) > 300 or len(answer) > MAX_ANSWER:
            raise ValueError(f'{location} 的条目过长，请拆分问题或正文后导入')
        self.characters += len(question) + len(answer)
        if self.characters > MAX_TEXT or len(self.entries) + len(self.products) >= MAX_ITEMS:
            raise ValueError('文字或条目数量过多，单次最多 500 条、50 万字，请拆分后导入')
        self.entries.append({'question': question, 'answer': answer, 'aliases': [],
                             'product_ids': [], 'review_required': True,
                             'source_location': location, 'generated_question': generated})

    def paragraphs(self, lines, location):
        """Recognise explicit Q/A; otherwise keep original paragraphs under editable titles."""
        heading, paragraph, question, answer = '', [], None, []

        def flush_paragraph():
            nonlocal paragraph
            if not paragraph:
                return
            text = '\n'.join(paragraph).strip()
            paragraph = []
            # Bound each ordinary chunk; do not truncate the original content.
            for offset in range(0, len(text), 1800):
                part = text[offset:offset+1800]
                first = part.split('\n', 1)[0][:90]
                title = (heading+' · '+first if heading else first)
                self.add(title[:300], part, f'{location} · 段落 {len(self.entries)+1}', True)

        def flush_qa():
            nonlocal question, answer
            if question is not None:
                self.add(question, '\n'.join(answer), location)
            question, answer = None, []

        for raw_line in lines:
            line = clean(raw_line)
            q = re.match(r'^(?:Q|问|问题|顾客问|客户问)\s*[:：]\s*(.+)$', line, re.I)
            a = re.match(r'^(?:A|答|答案|回答|客服回复)\s*[:：]\s*(.*)$', line, re.I)
            if q:
                flush_paragraph(); flush_qa(); question = q[1]
            elif a and question is not None:
                answer.append(a[1])
            elif question is not None:
                if line:
                    answer.append(line)
            elif line.startswith('#'):
                flush_paragraph(); heading = line.lstrip('#').strip()
            elif not line:
                flush_paragraph()
            else:
                paragraph.append(line)
        flush_qa(); flush_paragraph()
        if any(row['generated_question'] for row in self.entries):
            self.warn('部分内容按原文段落整理，问题或标题为自动摘取；请改成顾客常用问法并核对正文。')

    def table(self, rows, location):
        rows = [(number, [clean(cell) for cell in values]) for number, values in rows
                if any(clean(cell) for cell in values)]
        if not rows:
            return
        headers = [value.replace(' ', '').lower() for value in rows[0][1]]
        qcol = next((i for i, value in enumerate(headers) if value in QUESTION_HEADERS), None)
        acol = next((i for i, value in enumerate(headers) if value in ANSWER_HEADERS), None)
        if qcol is not None and acol is not None:
            for number, cells in rows[1:]:
                if len(cells) <= max(qcol, acol) or not cells[qcol] or not cells[acol]:
                    raise ValueError(f'{location} 第 {number} 行缺少问题或答案，请补齐后导入')
                self.add(cells[qcol], cells[acol], f'{location} · 第 {number} 行')
        elif self.catalog(rows, headers, location):
            return
        else:
            self.warn('没有识别到“问题 / 答案”表头的表格按行保留，请审核并修改标题；其他列也会出现在正文中。')
            for number, cells in rows:
                labels = [f'列{i+1}：{value}' for i, value in enumerate(cells) if value]
                self.add(next((value for value in cells if value), location)[:200], '\n'.join(labels), f'{location} · 第 {number} 行', True)

    def catalog(self, rows, headers, location):
        fields = {field: headers.index(header) for field, names in CATALOG_HEADERS.items()
                  for header in headers if header in names}
        if 'title' not in fields or len(fields) < 2:
            return False
        for number, cells in rows[1:]:
            values = {field: cells[index] if index < len(cells) else '' for field, index in fields.items()}
            if values.get('title') and not values.get('product_id'):
                values['product_id'] = 'doc-' + hashlib.sha256(values['title'].encode()).hexdigest()[:16]
                self.warn('部分商品没有编号，已按名称生成本地编号；已有同款时请核对并填写本店的原编号。')
            self.characters += sum(map(len, values.values()))
            if self.characters > MAX_TEXT or len(self.entries) + len(self.products) >= MAX_ITEMS:
                raise ValueError('单次最多 500 条、50 万字，请拆分后导入')
            self.products.append({**values, 'source_location': f'{location} · 第 {number} 行'})
        if self.products:
            self.warn('已识别商品表。请核对商品编号、售价和库存；留空字段不会覆盖原资料。')
        return True


@dataclass
class Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)

    def text(self):
        return clean(''.join(child.text()+'\n' if isinstance(child, Node) else child for child in self.children))

    def find(self, predicate):
        return [child for item in self.children if isinstance(item, Node)
                for child in ([item] if predicate(item) else []) + item.find(predicate)]


class InertHTML(HTMLParser):
    IGNORED = {'script', 'style', 'noscript', 'nav', 'footer', 'button', 'form', 'svg', 'iframe', 'template'}
    VOID = {'br', 'img', 'hr', 'input', 'link', 'meta', 'source', 'wbr', 'embed', 'area', 'base', 'col', 'param', 'track'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node('root'); self.stack = [self.root]; self.ignored = []
        self.nodes = 0

    def handle_starttag(self, tag, attrs):
        if self.ignored:
            if tag not in self.VOID:
                self.ignored.append(tag)
            return
        values = dict(attrs)
        if tag in self.IGNORED or 'hidden' in values or values.get('aria-hidden') == 'true':
            if tag not in self.VOID:
                self.ignored.append(tag)
            return
        self.nodes += 1
        if self.nodes > 30_000 or len(self.stack) > 100:
            raise ValueError('HTML 结构过大或嵌套过深，请拆分后导入')
        if tag in self.VOID:
            if tag in {'br', 'hr'}:
                self.stack[-1].children.append('\n')
            return
        node = Node(tag, values); self.stack[-1].children.append(node); self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.ignored:
            if tag in self.ignored:
                self.ignored = self.ignored[:len(self.ignored)-1-self.ignored[::-1].index(tag)]
            return
        for index in range(len(self.stack)-1, 0, -1):
            if self.stack[index].tag == tag:
                self.stack = self.stack[:index]; return

    def handle_data(self, text):
        if not self.ignored:
            self.stack[-1].children.append(text)


def read_html(raw, result):
    parser = InertHTML(); parser.feed(decode_text(raw)); parser.close()
    has_class = lambda node, name: name in node.attrs.get('class', '').split()
    cards = parser.root.find(lambda node: has_class(node, 'card') and bool(node.find(lambda child: has_class(child, 'say'))))
    if cards:
        for number, card in enumerate(cards, 1):
            say = card.find(lambda node: has_class(node, 'say'))[0]
            triggers = card.find(lambda node: has_class(node, 'tim'))
            question = triggers[0].text() if triggers else say.text().split('\n')[0][:90]
            result.add(question, say.text(), f'话术卡片 {number}', True)
        result.warn('已按话术卡片提取，页面说明、附录和按钮未作为问答导入。示例价格、参数和承诺保留原文，请逐条核实后启用。')
        return
    lines = []
    def walk(node):
        if node.tag == 'table':
            if lines:
                result.paragraphs(lines, 'HTML 正文'); lines.clear()
            rows = [(i, [child.text() for child in row.children if isinstance(child, Node) and child.tag in {'th', 'td'}])
                    for i, row in enumerate(node.find(lambda item: item.tag == 'tr'), 1)]
            result.table(rows, 'HTML 表格')
        elif node.tag in {'p', 'li', 'pre', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}:
            if node.tag.startswith('h'):
                lines.append('# '+node.text())
            else:
                lines.extend([node.text(), ''])
        else:
            for child in node.children:
                if isinstance(child, Node):
                    walk(child)
                elif clean(child):
                    lines.append(clean(child))
    walk(parser.root)
    result.paragraphs(lines, 'HTML 正文')


def read_word(raw, result):
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    document = Document(io.BytesIO(raw))
    lines = []
    for number, block in enumerate(document.iter_inner_content(), 1):
        if isinstance(block, Paragraph):
            title = block.style and block.style.name.startswith(('Heading', 'Title'))
            lines.extend([('# ' if title else '') + block.text, ''])
        elif isinstance(block, Table):
            result.paragraphs(lines, 'Word 正文'); lines.clear()
            result.table([(i, [cell.text for cell in row.cells]) for i, row in enumerate(block.rows, 1)], f'Word 表格 {number}')
    result.paragraphs(lines, 'Word 正文')
    result.warn('Word 读取正文和表格；图片、文本框、批注、页眉页脚不作为知识条目，请检查是否遗漏重要资料。')


def read_excel(raw, suffix, result):
    if suffix == '.xlsx':
        from openpyxl import load_workbook
        book = load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        try:
            for sheet in book.worksheets:
                if sheet.sheet_state != 'visible':
                    result.warn('隐藏工作表未导入。'); continue
                rows = []
                for number, cells in enumerate(sheet.iter_rows(), 1):
                    if number > 5001 or len(cells) > 100:
                        raise ValueError('Excel 单表最多 5000 行、100 列，请拆分后导入')
                    if any(cell.data_type == 'f' for cell in cells):
                        raise ValueError(f'工作表“{sheet.title}”第 {number} 行包含公式，请先复制并粘贴为数值后导入')
                    rows.append((number, [cell.value for cell in cells]))
                result.table(rows, f'工作表“{sheet.title}”')
        finally:
            book.close()
    else:
        import xlrd
        book = xlrd.open_workbook(file_contents=raw, on_demand=True)
        try:
            for sheet in book.sheets():
                if sheet.visibility:
                    result.warn('隐藏工作表未导入。'); continue
                if sheet.nrows > 5000 or sheet.ncols > 100:
                    raise ValueError('Excel 单表最多 5000 行、100 列，请拆分后导入')
                result.table([(i+1, sheet.row_values(i)) for i in range(sheet.nrows)], f'工作表“{sheet.name}”')
        finally:
            book.release_resources()
        result.warn('旧版 XLS 读取单元格保存值，不计算公式；请核对日期、数字和公式结果。')
    result.warn('Excel 数据只生成待审核候选，不会自动修改已生效的商品或问答。')


def read_pdf(raw, result):
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(raw))
    if reader.is_encrypted:
        raise ValueError('PDF 已加密，请另存为未加密文件后导入')
    if len(reader.pages) > 100:
        raise ValueError('PDF 超过 100 页，请拆分后导入')
    empty = []
    for number, page in enumerate(reader.pages, 1):
        contents = page.get_contents()
        if contents is not None and len(contents.get_data()) > 10_000_000:
            raise ValueError(f'PDF 第 {number} 页过大，请简化或拆分后导入')
        text = clean(page.extract_text())
        if not text:
            empty.append(number); continue
        result.paragraphs(text.splitlines(), f'PDF 第 {number} 页')
    if empty:
        raise ValueError('PDF 第 '+ '、'.join(map(str, empty[:20]))+' 页没有可读取文字，可能是扫描图片或空白页；请先文字识别或移除空白页后重试，未生成部分版本')
    result.warn('PDF 按文字阅读顺序提取，分栏、表格和断行可能影响结果，请对照原页核对。图片内文字需要先做文字识别。')


def parse_document(filename, encoded):
    if not isinstance(filename, str) or not isinstance(encoded, str):
        raise ValueError('文件参数无效，请重新选择文件')
    name = filename.replace('\\', '/').rsplit('/', 1)[-1][:200]
    suffix = PurePosixPath(name).suffix.lower()
    if suffix == '.doc':
        raise ValueError('旧版 .doc 请用 Word 另存为 .docx 后导入')
    if suffix not in EXTENSIONS:
        raise ValueError('支持 Word .docx、Excel .xlsx/.xls、PDF、HTML 和 TXT')
    if len(encoded) > ((MAX_BYTES+2)//3)*4:
        raise ValueError('单次文件限 5MB，请拆分后导入')
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError('文件读取不完整，请重新选择文件') from exc
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError('文件为空或超过 5MB，请重新选择')
    result = Candidates(name)
    try:
        if suffix in {'.docx', '.xlsx'}:
            check_archive(raw)
        if suffix == '.docx':
            read_word(raw, result)
        elif suffix in {'.xlsx', '.xls'}:
            read_excel(raw, suffix, result)
        elif suffix == '.pdf':
            read_pdf(raw, result)
        elif suffix in {'.html', '.htm'}:
            read_html(raw, result)
        else:
            result.paragraphs(decode_text(raw).splitlines(), 'TXT 正文')
    except ImportError as exc:
        raise ValueError('文档读取组件未安装，请使用包含文档导入功能的新版完整安装包') from exc
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError('无法读取此文件，请检查格式、加密状态或重新另存后导入') from exc
    if not result.entries and not result.products:
        raise ValueError('没有提取到可用文字或完整问答，请检查原文件；图片内容需要先文字识别')
    result.warn('导入内容是待审核候选，不会自动启用。请核实商品范围、价格、时效、赔付和售后承诺。')
    return {'filename': name, 'sha256': hashlib.sha256(raw).hexdigest(), 'entries': result.entries,
            'products': result.products, 'warnings': result.warnings,
            'count': len(result.entries) + len(result.products)}
