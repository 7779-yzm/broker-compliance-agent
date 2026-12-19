# -*- coding: utf-8 -*-
"""导出工具层：Excel（交易所）、XML（反洗钱）、PDF（巨潮/打印归档）。

优先使用 openpyxl（若已安装）生成带样式的 xlsx；否则使用内置的 OOXML 写入器。
PDF 使用 PyMuPDF 直接排版中文字体；两者都缺失时抛出明确的导出错误。
"""

import os
import re
import time
import zipfile
from xml.sax.saxutils import escape, quoteattr

from config import OUTPUT_DIR

try:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    _OPENPYXL = True
except ImportError:  # pragma: no cover
    _OPENPYXL = False

try:
    import pymupdf as _fitz
except ImportError:  # pragma: no cover
    try:
        import fitz as _fitz
    except ImportError:
        _fitz = None


class ExportError(RuntimeError):
    pass


def ensure_output_dir():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    return OUTPUT_DIR


def safe_name(text):
    cleaned = re.sub(r"[\\/:*?\"<>|\s]+", "_", str(text)).strip("_")
    return cleaned[:60] or "report"


def _timestamp():
    return time.strftime("%Y%m%d_%H%M%S")


# ---------------------------------------------------------------- Excel
def export_xlsx(path, title, fields, details, columns):
    if _OPENPYXL:
        return _export_xlsx_openpyxl(path, title, fields, details, columns)
    return _export_xlsx_minimal(path, title, fields, details, columns)


def _export_xlsx_openpyxl(path, title, fields, details, columns):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "报送数据"
    thin = Side(style="thin", color="BFCEC3")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill("solid", fgColor="EEF4EF")
    title_font = Font(name="微软雅黑", size=14, bold=True, color="1E2A24")
    head_font = Font(name="微软雅黑", size=10.5, bold=True, color="2B4A3A")
    body_font = Font(name="微软雅黑", size=10, color="1E2A24")

    total_cols = max(len(columns), 2)
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=total_cols)
    cell = sheet.cell(row=1, column=1, value=title)
    cell.font = title_font
    cell.alignment = Alignment(horizontal="center", vertical="center")
    sheet.row_dimensions[1].height = 28

    row = 3
    for name, value in fields.items():
        label = sheet.cell(row=row, column=1, value=name)
        label.font = head_font
        label.fill = head_fill
        label.border = border
        value_cell = sheet.cell(row=row, column=2, value=value)
        value_cell.font = body_font
        value_cell.border = border
        row += 1

    row += 1
    for idx, name in enumerate(columns, start=1):
        head = sheet.cell(row=row, column=idx, value=name)
        head.font = head_font
        head.fill = head_fill
        head.alignment = Alignment(horizontal="center", vertical="center")
        head.border = border
    row += 1
    for item in details:
        for idx, name in enumerate(columns, start=1):
            value = item.get(name, "")
            cell = sheet.cell(row=row, column=idx, value=value)
            cell.font = body_font
            cell.border = border
            if isinstance(value, float):
                cell.number_format = "#,##0.00"
        row += 1

    for idx, name in enumerate(columns, start=1):
        width = 22 if idx <= 2 else 18
        sheet.column_dimensions[get_column_letter(idx)].width = width
    sheet.freeze_panes = sheet.cell(row=4 + len(fields) + 2, column=1)
    workbook.save(path)
    return path


def _export_xlsx_minimal(path, title, fields, details, columns):
    """无 openpyxl 时的兜底：生成最小可用的 xlsx（inlineStr）。"""
    def col_letter(idx):
        letters = ""
        while idx:
            idx, rem = divmod(idx - 1, 26)
            letters = chr(65 + rem) + letters
        return letters

    rows = []
    rows.append([""] * len(columns))
    rows.append([title] + [""] * (len(columns) - 1))
    rows.append([""] * len(columns))
    for name, value in fields.items():
        rows.append([name, value] + [""] * (len(columns) - 2))
    rows.append([""] * len(columns))
    rows.append(list(columns))
    for item in details:
        rows.append([item.get(name, "") for name in columns])

    xml_rows = []
    for r_idx, row_values in enumerate(rows, start=1):
        cells = []
        for c_idx, value in enumerate(row_values, start=1):
            ref = "%s%d" % (col_letter(c_idx), r_idx)
            if isinstance(value, bool):
                value = str(value)
            if isinstance(value, (int, float)):
                cells.append('<c r="%s"><v>%s</v></c>' % (ref, value))
            elif value == "":
                continue
            else:
                cells.append('<c r="%s" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (ref, escape(str(value))))
        xml_rows.append('<row r="%d">%s</row>' % (r_idx, "".join(cells)))

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>%s</sheetData></worksheet>" % "".join(xml_rows)
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="报送数据" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return path


# ---------------------------------------------------------------- XML
def _xml_value(value):
    if value is None:
        return ""
    return escape(str(value))


def export_xml(path, report_type, fields, details, checks):
    lines = ['<?xml version="1.0" encoding="UTF-8"?>']
    lines.append('<Report type=%s generatedAt=%s>' % (quoteattr(report_type), quoteattr(time.strftime("%Y-%m-%d %H:%M:%S"))))
    lines.append("  <Fields>")
    for name, value in fields.items():
        lines.append('    <Field name=%s value=%s/>' % (quoteattr(name), quoteattr(_xml_value(value))))
    lines.append("  </Fields>")
    lines.append("  <Details>")
    for idx, item in enumerate(details, start=1):
        lines.append('    <Row index="%d">' % idx)
        for name, value in item.items():
            lines.append('      <Cell name=%s>%s</Cell>' % (quoteattr(name), _xml_value(value)))
        lines.append("    </Row>")
    lines.append("  </Details>")
    lines.append("  <Checks passed=%s>" % quoteattr(str(checks.get("passed", False)).lower()))
    for check in checks.get("checks", []):
        lines.append('    <Check name=%s passed=%s detail=%s/>' % (
            quoteattr(check["name"]), quoteattr(str(check["passed"]).lower()), quoteattr(_xml_value(check["detail"]))))
    lines.append("  </Checks>")
    lines.append("</Report>")
    with open(path, "w", encoding="utf-8") as fp:
        fp.write("\n".join(lines))
    return path


# ---------------------------------------------------------------- PDF
class _PdfWriter:
    def __init__(self, title, subtitle=""):
        if not _fitz:
            raise ExportError("当前环境未安装 PyMuPDF，无法生成 PDF")
        self.doc = _fitz.open()
        self.font = _fitz.Font("china-s")
        self.title = title
        self.subtitle = subtitle
        self.page = None
        self.y = 0
        self.page_no = 0
        self._new_page()

    def _new_page(self):
        self.page = self.doc.new_page(width=595, height=842)
        self.page_no += 1
        self.y = 64
        # 页眉
        self.page.insert_text((48, 42), self.title[:46], fontname="china-s", fontsize=8.5, color=(0.42, 0.48, 0.44))
        self.page.draw_line((48, 50), (547, 50), color=(0.78, 0.84, 0.8), width=0.6)
        # 页脚
        self.page.insert_text((48, 812), "内部资料 · 券商合规智能体平台生成", fontname="china-s", fontsize=7.5, color=(0.55, 0.6, 0.57))
        self.page.insert_text((500, 812), "第 %d 页" % self.page_no, fontname="china-s", fontsize=7.5, color=(0.55, 0.6, 0.57))

    def _wrap(self, text, size, width):
        lines, current = [], ""
        for char in str(text):
            if char == "\n":
                lines.append(current)
                current = ""
                continue
            if self.font.text_length(current + char, size) > width:
                lines.append(current)
                current = char
            else:
                current += char
        if current:
            lines.append(current)
        return lines or [""]

    def text(self, text, size=10.5, color=(0.12, 0.16, 0.14), indent=0, space_after=6, bold=False):
        width = 499 - indent
        for line in self._wrap(text, size, width):
            if self.y > 776:
                self._new_page()
            self.page.insert_text((48 + indent, self.y), line, fontname="china-s", fontsize=size, color=color)
            self.y += size * 1.55
        self.y += space_after

    def heading(self, text):
        if self.y > 742:
            self._new_page()
        self.y += 6
        self.page.insert_text((48, self.y), text, fontname="china-s", fontsize=12.5, color=(0.19, 0.29, 0.23))
        self.y += 20

    def label(self, name, value):
        if self.y > 776:
            self._new_page()
        self.page.insert_text((48, self.y), name, fontname="china-s", fontsize=10, color=(0.4, 0.47, 0.43))
        lines = self._wrap(str(value), 10, 380)
        for idx, line in enumerate(lines):
            if idx > 0:
                self.y += 16
                if self.y > 776:
                    self._new_page()
            self.page.insert_text((150, self.y), line, fontname="china-s", fontsize=10, color=(0.1, 0.15, 0.12))
        self.y += 17

    def table(self, columns, rows, col_widths=None):
        if not columns:
            return
        widths = col_widths or [499 / len(columns)] * len(columns)
        x = 48
        # 表头
        if self.y > 752:
            self._new_page()
        for idx, name in enumerate(columns):
            self.page.draw_rect(_fitz.Rect(x, self.y - 12, x + widths[idx], self.y + 8), color=(0.78, 0.84, 0.8), fill=(0.93, 0.96, 0.94))
            self.page.insert_text((x + 4, self.y), str(name)[:14], fontname="china-s", fontsize=9)
            x += widths[idx]
        self.y += 22
        for row in rows:
            x = 48
            cells = [str(row.get(name, "")) for name in columns]
            wrapped = [self._wrap(cell, 8.8, widths[idx] - 8) for idx, cell in enumerate(cells)]
            height = max(len(w) for w in wrapped) * 13 + 8
            if self.y + height > 780:
                self._new_page()
                x = 48
                for idx, name in enumerate(columns):
                    self.page.draw_rect(_fitz.Rect(x, self.y - 12, x + widths[idx], self.y + 8), color=(0.78, 0.84, 0.8), fill=(0.93, 0.96, 0.94))
                    self.page.insert_text((x + 4, self.y), str(name)[:14], fontname="china-s", fontsize=9)
                    x += widths[idx]
                self.y += 22
                x = 48
            for idx, lines in enumerate(wrapped):
                for line_idx, line in enumerate(lines):
                    self.page.insert_text((x + 4, self.y - 4 + line_idx * 12), line, fontname="china-s", fontsize=8.8)
                self.page.draw_rect(_fitz.Rect(x, self.y - 12, x + widths[idx], self.y - 12 + height), color=(0.86, 0.9, 0.87))
                x += widths[idx]
            self.y += height

    def save(self, path):
        if self.y > 60:
            pass
        self.doc.save(path)
        self.doc.close()
        return path


def export_pdf(path, title, report_name, fields, details, columns, checks, tenant_name=""):
    writer = _PdfWriter(title)
    writer.text(report_name, size=18, color=(0.1, 0.2, 0.15), space_after=4)
    writer.text("报送机构：%s　　生成时间：%s　　平台：券商合规智能体平台" % (tenant_name or fields.get("机构名称", ""), time.strftime("%Y-%m-%d %H:%M")), size=9, color=(0.4, 0.47, 0.43), space_after=10)
    writer.heading("一、基础信息")
    for name, value in fields.items():
        writer.label(name, value)
    writer.heading("二、明细数据")
    writer.table(columns, details)
    writer.heading("三、四项硬校验结果")
    writer.text("校验结论：%s" % ("通过" if checks.get("passed") else "未通过"), size=10.5, color=(0.16, 0.35, 0.26) if checks.get("passed") else (0.65, 0.25, 0.22))
    for check in checks.get("checks", []):
        writer.text("· %s：%s（%s）" % (check["name"], "通过" if check["passed"] else "未通过", check["detail"]), size=9.5, indent=8, space_after=2)
    writer.heading("四、声明")
    writer.text("本报告由券商合规智能体平台依据业务系统数据自动生成，数值未经人工修改；对外报送前须经合规负责人复核并留存校验记录。", size=9.5, space_after=2)
    writer.text("法规依据：《证券法》《上市公司信息披露管理办法》及交易所相关业务规则。", size=9.5)
    return writer.save(path)


# ---------------------------------------------------------------- 组装
def build_report_artifacts(tenant_id, tenant_name, report_type, report_name, template, fields, details, checks, thread_id):
    ensure_output_dir()
    stamp = _timestamp()
    base = "%s_%s_%s_%s" % (safe_name(tenant_name or tenant_id), safe_name(report_name), report_type, stamp)
    columns = template.get("detail_columns") or list(details[0].keys() if details else [])
    artifacts = []

    xlsx_path = os.path.join(OUTPUT_DIR, base + ".xlsx")
    export_xlsx(xlsx_path, report_name, fields, details, columns)
    artifacts.append({"type": "xlsx", "label": "交易所 Excel", "path": xlsx_path, "file": os.path.basename(xlsx_path)})

    xml_path = os.path.join(OUTPUT_DIR, base + ".xml")
    export_xml(xml_path, report_type, fields, details, checks)
    artifacts.append({"type": "xml", "label": "反洗钱 XML", "path": xml_path, "file": os.path.basename(xml_path)})

    pdf_path = os.path.join(OUTPUT_DIR, base + ".pdf")
    export_pdf(pdf_path, report_name, report_name, fields, details, columns, checks, tenant_name)
    artifacts.append({"type": "pdf", "label": "巨潮 PDF", "path": pdf_path, "file": os.path.basename(pdf_path)})

    for artifact in artifacts:
        artifact["size"] = os.path.getsize(artifact["path"])
        artifact["url"] = "/output/" + artifact["file"]
    return artifacts
