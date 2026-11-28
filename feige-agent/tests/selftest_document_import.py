"""Document format acceptance and the inactive / explicit-review / merged-version boundary."""
import base64
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.config import StoreRegistry
from app.service.document_import import parse_document, MAX_BYTES
from app.service.workbench import Workbench
from app.service.workbench_api import WorkbenchAPI


def parse(name, raw):
    return parse_document(name, base64.b64encode(raw).decode('ascii'))


def word_bytes():
    from docx import Document
    doc = Document()
    doc.add_paragraph('问：可以手洗吗？'); doc.add_paragraph('答：请按洗护标签操作。')
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text='问题'; table.rows[0].cells[1].text='答案'
    cells=table.add_row().cells; cells[0].text='有内衬吗？'; cells[1].text='测试款有内衬。'
    stream=io.BytesIO(); doc.save(stream); return stream.getvalue()


def excel_bytes(formula=False, legacy=False):
    if legacy:
        import xlwt
        book=xlwt.Workbook(); sheet=book.add_sheet('问答')
        for r, row in enumerate([['问题','答案'],['库存有多少？',0]]):
            for c, value in enumerate(row): sheet.write(r,c,value)
        stream=io.BytesIO(); book.save(stream); return stream.getvalue()
    from openpyxl import Workbook
    book=Workbook(); sheet=book.active; sheet.title='售前'
    sheet.append(['问题','答案']); sheet.append(['有内衬吗？','=1+1' if formula else '测试款有内衬。'])
    if not formula:
        sheet=book.create_sheet('洗护'); sheet.append(['question','answer']); sheet.append(['怎么洗？','按洗护标签。'])
    stream=io.BytesIO(); book.save(stream); book.close(); return stream.getvalue()


def pdf_bytes(blank=False):
    from reportlab.pdfgen import canvas
    stream=io.BytesIO(); doc=canvas.Canvas(stream)
    if not blank:
        doc.drawString(50,780,'Q: How to wash?'); doc.drawString(50,760,'A: Follow the care label.')
    doc.showPage(); doc.save(); return stream.getvalue()


class ExtractionAcceptance(unittest.TestCase):
    def test_word_paragraphs_and_table(self):
        result=parse('话术.docx',word_bytes())
        self.assertEqual([r['question'] for r in result['entries']],['可以手洗吗？','有内衬吗？'])
        self.assertEqual(result['entries'][0]['answer'],'请按洗护标签操作。')

    def test_excel_catalog_recognizes_price_stock_and_separate_qa(self):
        from openpyxl import Workbook
        book = Workbook()
        book.active.append(['商品编号', '商品名称', '售价', '库存'])
        book.active.append(['A', '测试台灯', '￥39.50', 0])
        faq = book.create_sheet('问答')
        faq.append(['问题', '答案'])
        faq.append(['怎么洗？', '请按标签。'])
        stream = io.BytesIO()
        book.save(stream)
        book.close()
        result = parse('商家资料.xlsx', stream.getvalue())
        self.assertEqual(result['count'], 2)
        self.assertEqual(result['products'][0]['stock'], '0')
        self.assertEqual(result['entries'][0]['question'], '怎么洗？')
        self.assertTrue(all(r['review_required'] for r in result['entries']))

    def test_excel_multiple_sheets(self):
        result=parse('问答.xlsx',excel_bytes())
        self.assertEqual(result['count'],2)
        self.assertIn('洗护',result['entries'][1]['source_location'])

    def test_legacy_excel_and_zero(self):
        result=parse('问答.xls',excel_bytes(legacy=True))
        self.assertEqual(float(result['entries'][0]['answer']),0)

    def test_excel_formula_is_not_evaluated_or_silently_dropped(self):
        with self.assertRaisesRegex(ValueError,'包含公式'):
            parse('问答.xlsx',excel_bytes(formula=True))

    def test_pdf_text(self):
        result=parse('care.pdf',pdf_bytes())
        self.assertEqual(result['entries'][0]['answer'],'Follow the care label.')
        self.assertIn('第 1 页',result['entries'][0]['source_location'])

    def test_pdf_no_text_has_no_partial_import(self):
        with self.assertRaisesRegex(ValueError,'文字识别'):
            parse('扫描.pdf',pdf_bytes(blank=True))

    def test_encrypted_pdf(self):
        from pypdf import PdfReader,PdfWriter
        reader=PdfReader(io.BytesIO(pdf_bytes())); writer=PdfWriter()
        writer.add_page(reader.pages[0]); writer.encrypt('test-password')
        stream=io.BytesIO(); writer.write(stream)
        with self.assertRaisesRegex(ValueError,'加密'):
            parse('encrypted.pdf',stream.getvalue())

    def test_html_is_inert_and_uses_visible_qa(self):
        raw=b'<script>bad()</script><style>.bad{}</style><nav>nav</nav><p>Q: Wash?</p><p>A: Hand wash.</p><footer>ad</footer>'
        result=parse('care.html',raw)
        self.assertEqual(result['count'],1)
        self.assertEqual(result['entries'][0]['answer'],'Hand wash.')
        self.assertNotIn('bad',json.dumps(result))

    def test_html_table(self):
        result=parse('table.htm','<table><tr><th>问题</th><th>答案</th></tr><tr><td>怎么洗？</td><td>按标签。</td></tr></table>'.encode())
        self.assertEqual(result['entries'][0]['answer'],'按标签。')

    def test_html_scriptless_cards_keep_original_claims_for_review(self):
        raw='<article class="card"><span class="tag tim">多少钱</span><p class="say">199 元。</p><p class="note">不要导入此备注</p></article>'
        result=parse('话术.html',raw.encode())
        self.assertEqual(result['entries'][0]['answer'],'199 元。')
        self.assertTrue(result['warnings'])
        self.assertNotIn('不要导入此备注',str(result))

    def test_text_encodings(self):
        for encoding in ('utf-8-sig','utf-16','gb18030'):
            result=parse('客服.txt','问：怎么洗？\n答：按标签操作。'.encode(encoding))
            self.assertEqual(result['entries'][0]['answer'],'按标签操作。')

    def test_plain_prose_keeps_content_for_editable_titles(self):
        result=parse('说明.txt','# 洗护\n建议查看标签。\n\n请勿随意漂白。'.encode())
        self.assertEqual(result['count'],2)
        self.assertEqual([r['answer'] for r in result['entries']],['建议查看标签。','请勿随意漂白。'])
        self.assertNotEqual(result['entries'][0]['question'],result['entries'][1]['question'])

    def test_generic_table_keeps_first_row(self):
        result=parse('普通表.html',b'<table><tr><td>first</td><td>0</td></tr><tr><td>second</td><td>yes</td></tr></table>')
        self.assertEqual(result['count'],2)
        self.assertIn('0',result['entries'][0]['answer'])

    def test_missing_answer_fails(self):
        with self.assertRaisesRegex(ValueError,'为空'):
            parse('incomplete.txt',b'Q: Missing answer?')

    def test_unsupported_empty_corrupt_oversize(self):
        for name,data in [('x.doc',b'old'),('x.exe',b'bad'),('x.txt',b''),('x.docx',b'bad'),('x.txt',b'a'*(MAX_BYTES+1))]:
            with self.subTest(name=name,length=len(data)),self.assertRaises(ValueError):
                parse(name,data)
        with self.assertRaisesRegex(ValueError,'不完整'):
            parse_document('x.txt','!not-base64!')

    def test_xml_entities_rejected(self):
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,'w') as archive:
            archive.writestr('word/document.xml','<!DOCTYPE root [<!ENTITY x "bad">]><root/>')
        with self.assertRaisesRegex(ValueError,'XML'):
            parse('unsafe.docx',stream.getvalue())


class ReviewAcceptance(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name)
        self.wb=Workbench(root/'reception',root/'stores',StoreRegistry(root/'registry.json',root/'stores'))
        self.wb.create_store('shop','合成测试店')
        self.api=WorkbenchAPI(self.wb)
        self.kb=self.wb.knowledge('shop')
        self.old=self.kb.stage('faq',[{'question':'旧问答','answer':'旧答案'}],'已核实资料')
        self.kb.activate(self.old)

    def candidate(self):
        return [{'question':'怎么洗？','answer':'已审核的洗护说明。','source_location':'TXT 正文'}]

    def test_extract_does_not_create_revision_or_activate(self):
        result=self.api.parse_document('shop','问答.txt',base64.b64encode('问：怎么洗？\n答：按标签。'.encode()).decode())
        self.assertTrue(result['ok'])
        with self.kb.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM revisions').fetchone()[0],1)
        self.assertEqual(self.kb.active('faq')['id'],self.old)

    def test_edited_draft_is_inactive_and_merged_until_explicit_review(self):
        row=self.wb.stage_document('shop',self.candidate(),'审核文档')
        self.assertEqual(row['active'],0)
        self.assertEqual(len(row['payload']),2)
        self.assertEqual(self.kb.active('faq')['id'],self.old)
        for reviewed in (False,'false',1):
            self.assertFalse(self.api.activate_revision('shop',row['id'],reviewed)['ok'])
        with self.assertRaises(ValueError): self.kb.activate(row['id'])
        self.assertTrue(self.api.activate_revision('shop',row['id'],True)['ok'])
        self.assertEqual(self.kb.active('faq')['payload'][1]['answer'],'已审核的洗护说明。')
        self.assertEqual(self.kb.publish_history()[0]['to_revision'],row['id'])

    def test_replace_requires_choice_and_preserves_old_until_enabled(self):
        row=self.wb.stage_document('shop',self.candidate(),'审核文档',merge=False)
        self.assertEqual(len(row['payload']),1)
        self.assertEqual(self.kb.active('faq')['id'],self.old)

    def test_scope_and_stale_base(self):
        p=self.kb.stage('products',[{'product_id':'A','title':'裙子'}],'商品')
        self.kb.activate(p)
        row=self.wb.stage_document('shop',self.candidate(),'文档','A')
        self.assertEqual(row['payload'][-1]['product_ids'],['A'])
        newer=self.kb.stage('faq',[{'question':'另一版','answer':'另一答'}],'其他更新')
        self.kb.activate(newer)
        self.assertFalse(self.api.activate_revision('shop',row['id'],True)['ok'])

    def test_empty_duplicate_scope_and_cross_store_rejected(self):
        for rows,product in [([],''),(self.candidate()*2,''),(self.candidate(),'missing'),([{'question':'','answer':'x'}],'')]:
            self.assertFalse(self.api.stage_document('shop',rows,'文档',product)['ok'])
        self.assertFalse(self.api.parse_document('other','a.txt','YQ==')['ok'])

    def test_original_json_and_csv_still_stage_only(self):
        faq=self.wb.stage('shop','faq','[{"question":"测试问","answer":"测试答"}]','JSON')
        products=self.wb.stage('shop','products','product_id,title,stock\nA,测试裙,0','CSV','csv')
        self.assertEqual(faq['active'],0);self.assertEqual(products['active'],0)
        self.assertEqual(self.kb.active('faq')['id'],self.old)

    def test_catalog_review_is_incremental_and_keeps_explicit_zero(self):
        initial = self.kb.stage('products',[{'product_id':'A','title':'原商品','price':49}], '原资料')
        self.kb.activate(initial)
        row = self.wb.stage_document_catalog('shop',[{'product_id':'A','title':'新名称','price':'','stock':'0'}], '表格')
        self.assertEqual(self.kb.active('products')['id'], initial)
        self.assertEqual(row['payload'][0]['price'], 49)
        self.assertEqual(row['payload'][0]['stock']['value'], 0)
        self.assertTrue(self.api.activate_revision('shop', row['id'], True)['ok'])
        with self.assertRaisesRegex(ValueError, '明确的数字'):
            self.wb.stage_document_catalog('shop',[{'product_id':'A','title':'新名称','price':'30-79'}], '表格')


if __name__=='__main__':unittest.main(verbosity=2)
