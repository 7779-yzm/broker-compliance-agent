# -*- coding: utf-8 -*-
"""文档工具层：内置样例材料、上传文档解析（PyMuPDF / 纯文本）、页码定位。

生产环境对应 PyMuPDF 抽取文本层 + PaddleOCR 处理扫描页。
本模块保留 page 级结构与 low_quality_pages 标记，审查阶段据此提示人工复核。
"""

import io
import json
import os
import re

from config import DATA_DIR

_CACHE = {}

try:  # PyMuPDF 为可选依赖：缺失时仅支持文本类文档
    import pymupdf as _fitz
except ImportError:  # pragma: no cover
    try:
        import fitz as _fitz
    except ImportError:
        _fitz = None


def _load(name):
    with open(os.path.join(DATA_DIR, name), "r", encoding="utf-8") as fp:
        return json.load(fp)


def load_docs():
    if "docs" not in _CACHE:
        data = _load("docs.json")
        _CACHE["docs"] = {doc["doc_id"]: doc for doc in data["docs"]}
        _CACHE["list"] = data["docs"]
        _CACHE["blacklist"] = data.get("blacklist", [])
    return _CACHE["list"]


def get_doc(doc_id):
    load_docs()
    return _CACHE["docs"].get(doc_id)


def get_blacklist():
    load_docs()
    return _CACHE["blacklist"]


def list_documents():
    return [
        {
            "doc_id": doc["doc_id"],
            "title": doc["title"],
            "doc_type": doc.get("doc_type", ""),
            "issuer": doc.get("issuer", ""),
            "period": doc.get("period", ""),
            "page_count": len(doc.get("pages", [])),
        }
        for doc in load_docs()
    ]


def parse_document(doc):
    pages = []
    blocks = []
    total_chars = 0
    low_quality = []
    for page in doc.get("pages", []):
        text = page.get("text", "")
        total_chars += len(text)
        if len(text.strip()) < 40:
            low_quality.append(int(page["page"]))
        pages.append({"page": int(page["page"]), "text": text, "chars": len(text)})
        for para in [p.strip() for p in text.split("\n") if p.strip()]:
            blocks.append({"page": int(page["page"]), "text": para})
    return {
        "doc_id": doc["doc_id"],
        "title": doc["title"],
        "doc_type": doc.get("doc_type", ""),
        "issuer": doc.get("issuer", ""),
        "period": doc.get("period", ""),
        "page_count": len(pages),
        "total_chars": total_chars,
        "ocr_pages": low_quality,
        "low_quality_pages": low_quality,
        "pages": pages,
        "blocks": blocks,
        "engine": "PyMuPDF（页面文本层）" if _fitz else "内置文本结构",
    }


def parse_upload(filename, content):
    """解析上传文件：PDF 用 PyMuPDF 逐页抽取；txt/md 按分页符或长度切分。"""
    name = filename or "uploaded.txt"
    lower = name.lower()
    pages = []
    low_quality = []
    engine = "plain-text"
    if lower.endswith(".pdf"):
        if not _fitz:
            raise ValueError("当前环境未安装 PyMuPDF，无法解析 PDF；请安装后重试或上传 txt/md 文件")
        engine = "PyMuPDF"
        pdf = _fitz.open(stream=content, filetype="pdf")
        try:
            for idx, page in enumerate(pdf):
                text = page.get_text("text")
                if len(text.strip()) < 40:
                    low_quality.append(idx + 1)
                pages.append({"page": idx + 1, "text": text})
        finally:
            pdf.close()
    elif lower.endswith((".txt", ".md")):
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            text = content.decode("gbk", errors="ignore")
        chunks = [c.strip() for c in text.split("\f") if c.strip()]
        if len(chunks) <= 1:
            chunks, buffer, size = [], [], 0
            for line in text.splitlines():
                buffer.append(line)
                size += len(line)
                if size >= 1400:
                    chunks.append("\n".join(buffer).strip())
                    buffer, size = [], 0
            if buffer:
                chunks.append("\n".join(buffer).strip())
        for idx, chunk in enumerate(chunks):
            pages.append({"page": idx + 1, "text": chunk})
    else:
        raise ValueError("仅支持 PDF / TXT / MD 文件；其他格式请转换为 PDF 后上传")

    if not pages or not any(p["text"].strip() for p in pages):
        raise ValueError("未能从文件中提取到文本（可能是扫描件且未启用 OCR）")

    title = os.path.splitext(os.path.basename(name))[0]
    doc_type = "披露文件"
    if "招股" in title:
        doc_type = "招股说明书"
    elif "年报" in title or "年度报告" in title:
        doc_type = "年度报告"
    elif "宣传" in title or "推介" in title:
        doc_type = "宣传推介材料"
    return {
        "doc_id": "",
        "title": title,
        "doc_type": doc_type,
        "issuer": "",
        "period": "",
        "pages": pages,
        "meta": {
            "net_assets": 0,
            "transactions": [],
            "counterparties": [],
            "required_items": [],
            "disclosed_items": [],
            "sums": None,
            "cited_regs": [],
        },
        "parse_info": {
            "engine": engine,
            "low_quality_pages": low_quality,
            "total_chars": sum(len(p["text"]) for p in pages),
        },
    }


def find_page(doc, keyword):
    for page in doc.get("pages", []):
        if keyword and keyword in page.get("text", ""):
            return int(page["page"])
    return None


def locate_snippet(doc, keyword, width=40):
    page_no = find_page(doc, keyword)
    if page_no is None:
        return None
    text = next(p["text"] for p in doc["pages"] if int(p["page"]) == page_no)
    pos = text.find(keyword)
    start = max(0, pos - width)
    end = min(len(text), pos + len(keyword) + width)
    return {
        "page": page_no,
        "snippet": ("……" if start > 0 else "") + text[start:end].replace("\n", " ") + ("……" if end < len(text) else ""),
    }


def guess_citations(doc):
    """从正文中识别对法规的引用（用于上传文档的法规时效交叉验证）。"""
    mapping = {}
    try:
        from tools import retrieval
        for clause in retrieval.load_regulations():
            mapping[clause["clause_no"].replace(" ", "")] = clause["reg_id"]
    except Exception:
        return []
    cites = []
    seen = set()
    for page in doc.get("pages", []):
        for match in re.finditer(r"第[一二三四五六七八九十百千0-9\.]+条", page.get("text", "")):
            clause_no = match.group(0)
            reg_id = mapping.get(clause_no)
            if reg_id and reg_id not in seen:
                seen.add(reg_id)
                cites.append({"reg_id": reg_id, "page": page["page"], "quote": page["text"][max(0, match.start() - 20):match.end() + 20]})
    return cites
