# -*- coding: utf-8 -*-
"""见室读本 A5 PDF 生成器（reportlab + 开源宋体 LXGW Neo ZhiSong）。

版式遵循 ~/.workbuddy/skills/seesmook-weekly-booklet：
  封面（见室读本 / seesmook / 日期）→ 目录 → 正文（新页）→ 封底（一句题记）
  正文页码：底部居中纯数字，从正文首页起算 1，封面 / 目录 / 封底无页码。

正文两端对齐由 CJKJustifiedPara 自行实现：reportlab 的 wordWrap='CJK'
配合 TA_JUSTIFY 只调 wordSpace，而中文是逐字切分（wordCount=1），
导致两端对齐实际不生效、右边缘参差。这里按字距（charSpace）精确铺满
版心宽度，末行不拉伸，并做基础的标点避头尾。
"""
import io
import os
import re
import threading
from datetime import date

from reportlab.lib import colors
from reportlab.lib.pagesizes import A5
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, Frame, NextPageTemplate,
                                PageBreak, PageTemplate, Paragraph, Spacer,
                                Table, TableStyle, Flowable)

FONT_NAME = "SeesSong"
FONT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", "LXGWNeoZhiSong.ttf")
_font_registered = False

INK = colors.HexColor("#1A1A1A")
GRAY = colors.HexColor("#888888")
MIDGRAY = colors.HexColor("#666666")
SOFT = colors.HexColor("#555555")
FAINT = colors.HexColor("#777777")
RULE = colors.HexColor("#CCCCCC")
QUOTE_INK = colors.HexColor("#333333")

# 中文标点避头尾
NO_START = set("，。、；：！？）》」』】〉…—·%,.;:!?)]}")  # 不出现在行首
NO_END = set("（《「『【〈([{")                            # 不出现在行尾


_font_lock = threading.Lock()


def _font():
    global _font_registered
    if not _font_registered:
        with _font_lock:
            if not _font_registered:
                pdfmetrics.registerFont(TTFont(FONT_NAME, FONT_PATH))
                _font_registered = True
    return FONT_NAME


def _esc(s):
    return (str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


class CJKJustifiedPara(Flowable):
    """中文两端对齐段落：逐字断行 + 字距均匀铺满，标点避头尾，末行左对齐。"""

    def __init__(self, text, style, justify=True):
        Flowable.__init__(self)
        self.text = str(text or "")
        self.style = style
        self.justify = justify
        self.spaceBefore = getattr(style, "spaceBefore", 0)
        self.spaceAfter = getattr(style, "spaceAfter", 0)
        self.keepWithNext = getattr(style, "keepWithNext", 0)
        self._lines = []
        self._avail = 0

    def _w(self, s):
        return pdfmetrics.stringWidth(s, self.style.fontName, self.style.fontSize)

    def wrap(self, availWidth, availHeight):
        s = self.style
        indent = getattr(s, "firstLineIndent", 0) or 0
        lines = []
        buf = ""
        first = True
        for ch in self.text:
            limit = availWidth - (indent if first else 0)
            cand = buf + ch
            if self._w(cand) > limit + 0.01 and buf:
                # 行尾禁则：把不能末尾的开括号带到下一行
                while len(buf) > 1 and buf[-1] in NO_END:
                    ch = buf[-1] + ch
                    buf = buf[:-1]
                # 行首禁则：把不能起行的标点连同前一字一起移到下一行
                if ch and ch[0] in NO_START and len(buf) > 1:
                    ch = buf[-1] + ch
                    buf = buf[:-1]
                lines.append(buf)
                buf = ch
                first = False
            else:
                buf = cand
        if buf:
            lines.append(buf)
        # 避免末行只剩 1~2 字的孤行：从倒数第二行末尾借字
        if len(lines) >= 2 and len(lines[-1]) <= 2 and len(lines[-2]) > 4:
            need = 3 - len(lines[-1])
            lines[-1] = lines[-2][-need:] + lines[-1]
            lines[-2] = lines[-2][:-need]
        self._lines = lines
        self._avail = availWidth
        return availWidth, len(lines) * s.leading

    def draw(self):
        c = self.canv
        s = self.style
        y = len(self._lines) * s.leading - s.leading
        ascent = pdfmetrics.getAscent(s.fontName, s.fontSize)
        for i, line in enumerate(self._lines):
            baseline = y + s.leading - ascent
            is_last = (i == len(self._lines) - 1)
            x = (getattr(s, "firstLineIndent", 0) or 0) if i == 0 else 0
            n = len(line)
            cs = 0.0
            if self.justify and not is_last and n >= 2:
                target = self._avail - x
                cs = (target - self._w(line)) / float(n - 1)
                cs = max(0.0, min(cs, s.fontSize * 0.4))  # 防止过度拉伸
            to = c.beginText()
            to.setTextOrigin(x, baseline)
            to.setFont(s.fontName, s.fontSize)
            to.setFillColor(s.textColor)
            to.setCharSpace(cs)
            to.textOut(line)
            c.drawText(to)
            y -= s.leading


def parse_blocks(text):
    """与 booklet.js 的 parseBlocks 保持一致：{type: p|h2|quote, text}"""
    out = []
    paras = re.split(r"\n{2,}", str(text or "").replace("\r\n", "\n").replace("\r", "\n"))
    for raw in paras:
        lines = [ln.strip() for ln in raw.split("\n") if ln.strip()]
        if not lines:
            continue
        buf = []

        def flush():
            if buf:
                out.append({"type": "p", "text": "".join(buf)})
                buf.clear()

        for ln in lines:
            if re.match(r"^##\s+", ln):
                flush()
                out.append({"type": "h2", "text": re.sub(r"^##\s+", "", ln)})
            elif ln.startswith(">"):
                flush()
                out.append({"type": "quote", "text": ln.lstrip(">").strip()})
            elif re.match(r"^#\s+", ln):
                flush()
                out.append({"type": "h2", "text": re.sub(r"^#\s+", "", ln)})
            else:
                buf.append(ln)
        flush()
    return out


def _draw_text(c, x, y, text, size, char_space, color):
    to = c.beginText()
    to.setTextOrigin(x, y)
    to.setFont(FONT_NAME, size)
    to.setFillColor(color)
    to.setCharSpace(char_space)
    to.textOut(text)
    c.drawText(to)


def _center_text(c, text, baseline_y, size, char_space, color, page_w):
    w = pdfmetrics.stringWidth(text, FONT_NAME, size) + char_space * max(len(text) - 1, 0)
    _draw_text(c, (page_w - w) / 2.0, baseline_y, text, size, char_space, color)


def build_pdf_bytes(opt=None):
    opt = opt or {}
    _font()
    W, H = A5
    left = right = 19 * mm
    top = bottom = 22 * mm
    avail = W - left - right

    title = (opt.get("title") or "语音转写稿").strip() or "语音转写稿"
    author = (opt.get("author") or "").strip()
    source = (opt.get("source") or "").strip()
    date_str = (opt.get("date") or "").strip()
    if not date_str:
        d = date.today()
        date_str = "%d年%d月%d日" % (d.year, d.month, d.day)
    motto = (opt.get("motto") or "").strip() or "在纸页之间"
    text = opt.get("text") or ""

    meta_parts = []
    if author:
        meta_parts.append("文 / " + author)
    if source:
        meta_parts.append(source)
    if date_str:
        meta_parts.append(date_str)
    meta = " · ".join(meta_parts)

    body_state = {"start": None}

    # ---------- 封面 ----------
    def on_cover(c, doc):
        c.saveState()
        y = H - 62 * mm
        _center_text(c, "见室读本", y - 20, 26, 26 * 0.45, INK, W)
        y -= 26 * 1.3
        y -= 6 * mm
        _center_text(c, "seesmook", y - 8, 9.5, 9.5 * 0.2, FAINT, W)
        y -= 9.5 * 1.2
        y -= 14 * mm
        c.setStrokeColor(RULE)
        c.setLineWidth(0.4)
        c.line(W / 2 - 12 * mm, y, W / 2 + 12 * mm, y)
        y -= 12 * mm
        _center_text(c, date_str, y - 9, 10, 10 * 0.24, SOFT, W)
        c.restoreState()

    # ---------- 目录 ----------
    def on_toc(c, doc):
        c.saveState()
        y = H - top
        _draw_text(c, left, y - 17, "目 录", 22, 22 * 0.5, INK)
        y -= 17 + 12 * mm
        c.setFont(FONT_NAME, 8)
        c.setFillColor(colors.HexColor("#AAAAAA"))
        c.drawString(left, y - 9.5, "01")
        c.setFont(FONT_NAME, 9.5)
        c.setFillColor(INK)
        c.drawString(left + 7 * mm, y - 9.5, title)
        if author:
            c.setFont(FONT_NAME, 7.5)
            c.setFillColor(GRAY)
            c.drawString(left + 7 * mm, y - 9.5 - 10, author)
        c.setFont(FONT_NAME, 9)
        c.setFillColor(MIDGRAY)
        pw = pdfmetrics.stringWidth("1", FONT_NAME, 9)
        c.drawString(W - right - pw, y - 9.5, "1")
        c.restoreState()

    # ---------- 正文页码 ----------
    def on_body(c, doc):
        if body_state["start"] is None:
            body_state["start"] = doc.page
        num = doc.page - body_state["start"] + 1
        c.saveState()
        c.setFont(FONT_NAME, 8.5)
        c.setFillColor(GRAY)
        c.drawCentredString(W / 2.0, 9.5 * mm, str(num))
        c.restoreState()

    # ---------- 封底 ----------
    def on_back(c, doc):
        c.saveState()
        _center_text(c, motto, H / 2.0 - 4, 10.5, 10.5 * 0.15, QUOTE_INK, W)
        c.restoreState()

    # ---------- 正文样式 ----------
    st_title = ParagraphStyle("title", fontName=FONT_NAME, fontSize=17, leading=17 * 1.35,
                              textColor=INK, wordWrap="CJK", spaceAfter=0)
    st_meta = ParagraphStyle("meta", fontName=FONT_NAME, fontSize=8.5, leading=13,
                             textColor=GRAY, wordWrap="CJK", spaceAfter=0)
    st_body = ParagraphStyle("body", fontName=FONT_NAME, fontSize=9.8, leading=9.8 * 1.9,
                             textColor=INK, firstLineIndent=2 * 9.8,
                             wordWrap="CJK", spaceAfter=0.8 * 9.8)
    st_h2 = ParagraphStyle("h2", fontName=FONT_NAME, fontSize=11.8, leading=11.8 * 1.45,
                           textColor=INK, wordWrap="CJK",
                           spaceBefore=11.8 * 1.6, spaceAfter=11.8 * 0.6, keepWithNext=1)
    st_quote = ParagraphStyle("quote", fontName=FONT_NAME, fontSize=9.5, leading=9.5 * 1.85,
                              textColor=QUOTE_INK, firstLineIndent=0, wordWrap="CJK")

    story = [Spacer(1, 1), NextPageTemplate("toc"), PageBreak(), Spacer(1, 1),
             NextPageTemplate("body"), PageBreak(),
             Paragraph(_esc(title), st_title)]
    if meta:
        story.append(Spacer(1, 3 * mm))
        story.append(Paragraph(_esc(meta), st_meta))
    story.append(Spacer(1, 9 * mm))

    for b in parse_blocks(text):
        if b["type"] == "h2":
            story.append(Paragraph(_esc(b["text"]), st_h2))
        elif b["type"] == "quote":
            tbl = Table([[CJKJustifiedPara(b["text"], st_quote, justify=True)]],
                        colWidths=[avail - 1.5 * 9.8 - 10])
            tbl.setStyle(TableStyle([
                ("LINEBEFORE", (0, 0), (0, -1), 0.8, RULE),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]))
            tbl.hAlign = "LEFT"
            story.append(Spacer(1, 0.5 * mm))
            story.append(tbl)
            story.append(Spacer(1, 1 * mm))
        else:
            story.append(CJKJustifiedPara(b["text"], st_body, justify=True))

    story += [NextPageTemplate("back"), PageBreak(), Spacer(1, 1)]

    buf = io.BytesIO()
    doc = BaseDocTemplate(buf, pagesize=A5, leftMargin=left, rightMargin=right,
                          topMargin=top, bottomMargin=bottom,
                          title="见室读本 · " + title, author=author or "见室听写 · 语音转写",
                          creator="见室读本 · 见室听写")
    full_frame = Frame(0, 0, W, H, leftPadding=0, rightPadding=0, topPadding=0,
                       bottomPadding=0, id="full")
    body_frame = Frame(left, bottom, avail, H - top - bottom, leftPadding=0,
                       rightPadding=0, topPadding=0, bottomPadding=0, id="body")
    doc.addPageTemplates([
        PageTemplate(id="cover", frames=[full_frame], onPage=on_cover),
        PageTemplate(id="toc", frames=[full_frame], onPage=on_toc),
        PageTemplate(id="body", frames=[body_frame], onPage=on_body),
        PageTemplate(id="back", frames=[full_frame], onPage=on_back),
    ])
    doc.build(story)
    return buf.getvalue()
