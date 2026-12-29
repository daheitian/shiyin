/* 见室读本（seesmook）成册模块 · 见室听写
 * 依据 ~/.workbuddy/skills/seesmook-weekly-booklet 的 A5 版式规范：
 * 封面（见室读本 / seesmook / 日期）→ 目录 → 正文（每篇新页）→ 封底（一句题记）
 * 导出：A5 打印 HTML（另存为 PDF）、EPUB 3（纯前端 zip，store 模式）、ima/见室文库 Markdown
 */
(function (root) {
  "use strict";

  const XML_ESC = s => String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&apos;");

  function pad2(n) { return n < 10 ? "0" + n : "" + n; }

  function dateParts(d) {
    const dt = d instanceof Date ? d : new Date();
    return {
      cn: dt.getFullYear() + "年" + (dt.getMonth() + 1) + "月" + dt.getDate() + "日",
      iso: dt.getFullYear() + "-" + pad2(dt.getMonth() + 1) + "-" + pad2(dt.getDate()),
      compact: "" + dt.getFullYear() + pad2(dt.getMonth() + 1) + pad2(dt.getDate()),
    };
  }

  // 把纯文本/轻量 Markdown 解析成块：{type:'p'|'h2'|'quote', text}
  function parseBlocks(text) {
    const out = [];
    const paras = String(text || "").replace(/\r\n?/g, "\n").split(/\n{2,}/);
    for (const raw of paras) {
      const lines = raw.split("\n").map(s => s.trim()).filter(Boolean);
      if (!lines.length) continue;
      let buf = [];
      const flush = () => {
        if (!buf.length) return;
        out.push({ type: "p", text: buf.join("") });
        buf = [];
      };
      for (const ln of lines) {
        if (/^##\s+/.test(ln)) { flush(); out.push({ type: "h2", text: ln.replace(/^##\s+/, "") }); }
        else if (/^>\s?/.test(ln)) { flush(); out.push({ type: "quote", text: ln.replace(/^>\s?/, "") }); }
        else if (/^#\s+/.test(ln)) { flush(); out.push({ type: "h2", text: ln.replace(/^#\s+/, "") }); }
        else buf.push(ln);
      }
      flush();
    }
    return out;
  }

  function metaLine(opt) {
    const parts = [];
    if (opt.author) parts.push("文 / " + opt.author);
    if (opt.source) parts.push(opt.source);
    if (opt.date) parts.push(opt.date);
    return parts.join(" · ");
  }

  // ---------- A5 打印 HTML（PDF） ----------
  function buildHtml(opt) {
    opt = opt || {};
    const title = opt.title || "语音转写稿";
    const dateStr = opt.date || dateParts().cn;
    const motto = opt.motto || "在纸页之间";
    const blocks = parseBlocks(opt.text);
    const meta = metaLine(opt);

    const body = blocks.map(b => {
      if (b.type === "h2") return '<h2>' + XML_ESC(b.text) + "</h2>";
      if (b.type === "quote") return "<blockquote><p>" + XML_ESC(b.text) + "</p></blockquote>";
      return "<p>" + XML_ESC(b.text) + "</p>";
    }).join("\n");

    const css = `
@page { size: A5 portrait; margin: 22mm 19mm 22mm 19mm; }
@page :first { margin: 0; }
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body {
  font-family: "Noto Serif CJK SC", "Noto Serif SC", "Source Han Serif SC", "Songti SC", "STSong", "SimSun", Georgia, serif;
  color: #1A1A1A; background: #FFFFFF; font-size: 9.8pt; line-height: 1.9;
  -webkit-font-smoothing: antialiased; -webkit-print-color-adjust: exact; print-color-adjust: exact;
}
p { margin: 0 0 0.8em 0; text-indent: 2em; text-align: justify; text-justify: inter-ideograph; orphans: 2; widows: 2; }
.cover { page-break-after: always; break-after: page; height: 210mm; display: flex; flex-direction: column; align-items: center; padding-top: 62mm; text-align: center; }
.cover .pub { font-size: 26pt; font-weight: 400; letter-spacing: 0.45em; margin-right: -0.45em; color: #1A1A1A; line-height: 1.3; }
.cover .imprint { font-family: Georgia, "Times New Roman", serif; font-size: 9.5pt; letter-spacing: 0.2em; color: #777777; margin-top: 6mm; text-transform: lowercase; }
.cover .hairline { width: 24mm; height: 0.5pt; background: #CCCCCC; margin: 14mm 0 12mm 0; }
.cover .date { font-size: 10pt; letter-spacing: 0.24em; margin-right: -0.24em; color: #555555; }
.cover .issue { font-size: 9pt; letter-spacing: 0.2em; color: #888888; margin-top: 3mm; }
.toc { page-break-after: always; break-after: page; }
.toc h1 { font-size: 22pt; font-weight: 400; letter-spacing: 0.5em; margin: 0 0 12mm 0; color: #1A1A1A; }
.toc .entry { display: flex; align-items: baseline; margin-bottom: 2.8mm; }
.toc .num { font-family: Georgia, serif; font-size: 8pt; color: #AAAAAA; width: 7mm; flex-shrink: 0; }
.toc .t-main { flex: 1; padding-right: 3mm; }
.toc .t-title { font-size: 9.5pt; line-height: 1.4; color: #1A1A1A; }
.toc .t-author { font-size: 7.5pt; color: #888888; margin-top: 0.3mm; line-height: 1.3; letter-spacing: 0.03em; }
.toc .t-page { font-family: Georgia, serif; font-size: 9pt; color: #666666; flex-shrink: 0; }
.article { page-break-before: always; break-before: page; }
.article .a-title { font-size: 17pt; font-weight: 500; line-height: 1.35; margin: 0; color: #1A1A1A; }
.article .a-meta { font-size: 8.5pt; color: #888888; margin-top: 3mm; letter-spacing: 0.02em; }
.article .a-open-space { height: 9mm; }
.article h2 { font-size: 11.8pt; font-weight: 500; margin: 1.6em 0 0.6em 0; line-height: 1.45; color: #1A1A1A; break-after: avoid; }
.article blockquote { margin: 0.4em 0 0.9em 1.5em; padding-left: 1em; border-left: 1pt solid #CCCCCC; color: #333333; font-family: "KaiTi", "STKaiti", "Kaiti SC", "STSong", serif; font-size: 9.5pt; line-height: 1.85; text-indent: 0; }
.article blockquote p { text-indent: 0; text-align: justify; text-justify: inter-ideograph; orphans: 2; widows: 2; }
.backcover { page-break-before: always; break-before: page; height: 166mm; display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center; }
.backcover .bc-motto { font-size: 10.5pt; color: #333333; letter-spacing: 0.15em; margin-right: -0.15em; }
@media screen {
  body { background: #ECEAE4; padding: 28px 0; }
  .book { width: 148mm; margin: 0 auto; background: #fff; box-shadow: 0 2px 26px rgba(0,0,0,.14); padding: 22mm 19mm; }
  .book .cover { height: 166mm; padding-top: 42mm; }
  .printbar { position: fixed; top: 14px; left: 50%; transform: translateX(-50%); z-index: 10; }
  .printbar button { font: 13px/1.4 -apple-system, "Segoe UI", "PingFang SC", sans-serif; padding: 8px 18px; border-radius: 999px; border: 1px solid #d5d2cb; background: #fff; color: #1d1c1a; cursor: pointer; box-shadow: 0 2px 10px rgba(0,0,0,.08); }
}
@media print {
  .printbar { display: none !important; }
  .book { width: auto; margin: 0; padding: 0; box-shadow: none; background: #fff; }
  .book .cover { height: 210mm; padding-top: 62mm; }
}
`;

    const html = '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">' +
      '<meta name="viewport" content="width=device-width, initial-scale=1">' +
      "<title>见室读本 · " + XML_ESC(title) + "</title><style>" + css + "</style></head><body>" +
      '<div class="printbar"><button type="button" onclick="window.print()">打印 / 另存为 PDF</button></div>' +
      '<div class="book">' +
      '<div class="cover"><div class="pub">见室读本</div><div class="imprint">seesmook</div>' +
      '<div class="hairline"></div><div class="date">' + XML_ESC(dateStr) + "</div></div>" +
      '<div class="toc"><h1>目 录</h1><div class="entry"><span class="num">01</span>' +
      '<div class="t-main"><div class="t-title">' + XML_ESC(title) + "</div>" +
      (opt.author ? '<div class="t-author">' + XML_ESC(opt.author) + "</div>" : "") +
      '</div><span class="t-page">1</span></div></div>' +
      '<div class="article"><div class="a-title">' + XML_ESC(title) + "</div>" +
      (meta ? '<div class="a-meta">' + XML_ESC(meta) + "</div>" : "") +
      '<div class="a-open-space"></div>' + body + "</div>" +
      '<div class="backcover"><div class="bc-motto">' + XML_ESC(motto) + "</div></div>" +
      "</div></body></html>";
    return html;
  }

  // ---------- 纯前端 ZIP（store 模式，足够 EPUB 使用） ----------
  const CRC_TABLE = (function () {
    const t = new Uint32Array(256);
    for (let n = 0; n < 256; n++) {
      let c = n;
      for (let k = 0; k < 8; k++) c = c & 1 ? (0xEDB88320 ^ (c >>> 1)) : (c >>> 1);
      t[n] = c >>> 0;
    }
    return t;
  })();

  function crc32(u8) {
    let c = 0xFFFFFFFF;
    for (let i = 0; i < u8.length; i++) c = CRC_TABLE[(c ^ u8[i]) & 0xFF] ^ (c >>> 8);
    return (c ^ 0xFFFFFFFF) >>> 0;
  }

  function zipStore(entries) {
    const enc = new TextEncoder();
    const parts = [], central = [];
    let offset = 0;
    const now = new Date();
    const dosTime = ((now.getHours() << 11) | (now.getMinutes() << 5) | (now.getSeconds() >> 1)) & 0xFFFF;
    const dosDate = (((now.getFullYear() - 1980) << 9) | ((now.getMonth() + 1) << 5) | now.getDate()) & 0xFFFF;
    for (const e of entries) {
      const nameBytes = enc.encode(e.name);
      const data = e.data;
      const crc = crc32(data);
      const local = new Uint8Array(30 + nameBytes.length);
      const dv = new DataView(local.buffer);
      dv.setUint32(0, 0x04034b50, true);
      dv.setUint16(4, 20, true);
      dv.setUint16(6, 0x0800, true); // UTF-8 文件名
      dv.setUint16(8, 0, true);      // store
      dv.setUint16(10, dosTime, true);
      dv.setUint16(12, dosDate, true);
      dv.setUint32(14, crc, true);
      dv.setUint32(18, data.length, true);
      dv.setUint32(22, data.length, true);
      dv.setUint16(26, nameBytes.length, true);
      dv.setUint16(28, 0, true);
      local.set(nameBytes, 30);
      parts.push(local, data);

      const cen = new Uint8Array(46 + nameBytes.length);
      const cv = new DataView(cen.buffer);
      cv.setUint32(0, 0x02014b50, true);
      cv.setUint16(4, 20, true);
      cv.setUint16(6, 20, true);
      cv.setUint16(8, 0x0800, true);
      cv.setUint16(10, 0, true);
      cv.setUint16(12, dosTime, true);
      cv.setUint16(14, dosDate, true);
      cv.setUint32(16, crc, true);
      cv.setUint32(20, data.length, true);
      cv.setUint32(24, data.length, true);
      cv.setUint16(28, nameBytes.length, true);
      cv.setUint16(30, 0, true);
      cv.setUint16(32, 0, true);
      cv.setUint16(34, 0, true);
      cv.setUint16(36, 0, true);
      cv.setUint32(38, 0, true);
      cv.setUint32(42, offset, true);
      cen.set(nameBytes, 46);
      central.push(cen);
      offset += local.length + data.length;
    }
    let cdSize = 0;
    for (const c of central) cdSize += c.length;
    const end = new Uint8Array(22);
    const ev = new DataView(end.buffer);
    ev.setUint32(0, 0x06054b50, true);
    ev.setUint16(4, 0, true);
    ev.setUint16(6, 0, true);
    ev.setUint16(8, central.length, true);
    ev.setUint16(10, central.length, true);
    ev.setUint32(12, cdSize, true);
    ev.setUint32(16, offset, true);
    ev.setUint16(20, 0, true);
    const total = offset + cdSize + 22;
    const out = new Uint8Array(total);
    let p = 0;
    for (const b of parts) { out.set(b, p); p += b.length; }
    for (const c of central) { out.set(c, p); p += c.length; }
    out.set(end, p);
    return out;
  }

  // ---------- EPUB 3 ----------
  function epubBlocks(blocks) {
    return blocks.map(b => {
      if (b.type === "h2") return "<h2>" + XML_ESC(b.text) + "</h2>";
      if (b.type === "quote") return "<blockquote><p>" + XML_ESC(b.text) + "</p></blockquote>";
      return "<p>" + XML_ESC(b.text) + "</p>";
    }).join("\n");
  }

  function uuid4() {
    try {
      if (root.crypto && root.crypto.randomUUID) return root.crypto.randomUUID();
    } catch (_) {}
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, c => {
      const r = (Math.random() * 16) | 0;
      return (c === "x" ? r : (r & 0x3) | 0x8).toString(16);
    });
  }

  function buildEpubBytes(opt) {
    opt = opt || {};
    const title = opt.title || "语音转写稿";
    const dateStr = opt.date || dateParts().cn;
    const motto = opt.motto || "在纸页之间";
    const blocks = parseBlocks(opt.text);
    const meta = metaLine(opt);
    const enc = new TextEncoder();
    const uid = "urn:uuid:" + uuid4();
    const modified = new Date().toISOString().replace(/\.\d+Z$/, "Z");

    const css = `html,body{margin:0;padding:0}
body{font-family:"Noto Serif CJK SC","Songti SC","STSong","SimSun",Georgia,serif;color:#1A1A1A;line-height:1.9;font-size:1em;text-align:justify}
h1{font-size:1.5em;font-weight:500;line-height:1.35;margin:1.1em 0 .5em}
h2{font-size:1.15em;font-weight:500;margin:1.6em 0 .6em;line-height:1.45}
p{text-indent:2em;margin:0 0 .8em}
.meta{font-size:.85em;color:#888888;margin:0 0 2em;text-indent:0;letter-spacing:.02em}
blockquote{margin:.4em 0 .9em 1.5em;padding-left:1em;border-left:1pt solid #CCCCCC;color:#333333;font-family:"Kaiti","STKaiti","KaiTi",serif;text-indent:0}
blockquote p{text-indent:0}
.cover{text-align:center;padding-top:32%}
.cover .pub{font-size:2em;letter-spacing:.45em;margin-right:-.45em;line-height:1.3}
.cover .imprint{font-family:Georgia,"Times New Roman",serif;font-size:.85em;letter-spacing:.2em;color:#777777;margin-top:1.2em}
.cover .hairline{width:24mm;height:0;border-top:.5pt solid #CCCCCC;margin:2.2em auto}
.cover .date{font-size:.95em;letter-spacing:.24em;margin-right:-.24em;color:#555555}
.colophon{text-align:center;padding-top:38%}
.colophon p{text-indent:0;text-align:center;color:#333333;letter-spacing:.15em}
`;

    const xhead = (t) => '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n' +
      '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN" lang="zh-CN">\n' +
      "<head><meta charset=\"utf-8\"/><title>" + XML_ESC(t) + "</title>" +
      '<link rel="stylesheet" type="text/css" href="style.css"/></head>\n<body>\n';

    const coverXhtml = xhead("封面") +
      '<section class="cover" epub:type="cover"><div class="pub">见室读本</div>' +
      '<div class="imprint">seesmook</div><div class="hairline"></div>' +
      '<div class="date">' + XML_ESC(dateStr) + "</div></section>\n</body>\n</html>\n";

    const chXhtml = xhead(title) +
      "<h1>" + XML_ESC(title) + "</h1>\n" +
      (meta ? '<p class="meta">' + XML_ESC(meta) + "</p>\n" : "") +
      epubBlocks(blocks) + "\n</body>\n</html>\n";

    const colophonXhtml = xhead("题记") +
      '<section class="colophon"><p>' + XML_ESC(motto) + "</p></section>\n</body>\n</html>\n";

    const navXhtml = xhead("目录") +
      '<nav epub:type="toc" id="toc"><h1>目录</h1><ol>' +
      '<li><a href="ch1.xhtml">' + XML_ESC(title) + "</a></li>" +
      '<li><a href="colophon.xhtml">题记</a></li>' +
      "</ol></nav>\n</body>\n</html>\n";

    const opf = '<?xml version="1.0" encoding="utf-8"?>\n' +
      '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid" xml:lang="zh-CN">\n' +
      '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n' +
      '<dc:identifier id="uid">' + XML_ESC(uid) + "</dc:identifier>\n" +
      "<dc:title>" + XML_ESC(title) + "</dc:title>\n" +
      "<dc:creator>" + XML_ESC(opt.author || "见室听写 · 语音转写") + "</dc:creator>\n" +
      "<dc:language>zh-CN</dc:language>\n" +
      '<meta property="dcterms:modified">' + modified + "</meta>\n" +
      "</metadata>\n<manifest>\n" +
      '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>\n' +
      '<item id="css" href="style.css" media-type="text/css"/>\n' +
      '<item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>\n' +
      '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>\n' +
      '<item id="colophon" href="colophon.xhtml" media-type="application/xhtml+xml"/>\n' +
      "</manifest>\n<spine>\n" +
      '<itemref idref="cover"/>\n<itemref idref="ch1"/>\n<itemref idref="colophon"/>\n' +
      "</spine>\n</package>\n";

    const container = '<?xml version="1.0" encoding="UTF-8"?>\n' +
      '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n' +
      '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>\n' +
      "</container>\n";

    return zipStore([
      { name: "mimetype", data: enc.encode("application/epub+zip") },
      { name: "META-INF/container.xml", data: enc.encode(container) },
      { name: "OEBPS/content.opf", data: enc.encode(opf) },
      { name: "OEBPS/style.css", data: enc.encode(css) },
      { name: "OEBPS/nav.xhtml", data: enc.encode(navXhtml) },
      { name: "OEBPS/cover.xhtml", data: enc.encode(coverXhtml) },
      { name: "OEBPS/ch1.xhtml", data: enc.encode(chXhtml) },
      { name: "OEBPS/colophon.xhtml", data: enc.encode(colophonXhtml) },
    ]);
  }

  function buildEpub(opt) {
    const bytes = buildEpubBytes(opt);
    return new Blob([bytes], { type: "application/epub+zip" });
  }

  // ---------- ima / 见室文库 Markdown ----------
  function buildImaMd(opt) {
    opt = opt || {};
    const title = opt.title || "语音转写稿";
    const body = String(opt.text || "").trim();
    const dateStr = opt.date || dateParts().cn;
    const src = opt.source ? "> 来源：" + opt.source : "> 来源：语音转写（见室听写 · 本地识别）";
    const extra = [];
    if (opt.author) extra.push("作者：" + opt.author);
    if (opt.langName) extra.push("语言：" + opt.langName);
    extra.push("日期：" + dateStr);
    return "# " + title + "\n\n" + body + "\n\n---\n\n" + src + "\n> " + extra.join(" · ") + "\n";
  }

  root.SeesBooklet = {
    buildHtml: buildHtml,
    buildEpub: buildEpub,
    buildEpubBytes: buildEpubBytes,
    buildImaMd: buildImaMd,
    parseBlocks: parseBlocks,
    dateParts: dateParts,
  };
})(typeof window !== "undefined" ? window : globalThis);
