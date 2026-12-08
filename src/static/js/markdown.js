// 极简 Markdown 渲染器(与 app.js 共用全局函数)
// 支持:代码块、标题、列表、引用、表格、粗体、行内代码、段落
// 注意:所有输出都先经 escapeHtml,避免模型返回内容造成 XSS。

function isTableSeparator(line) {
    const t = line.trim();
    if (!t.includes("-")) return false;
    // 形如 | --- | :---: | ---: |,至少两列
    return /^\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)+\|?$/.test(t);
}

function splitTableRow(line) {
    let t = line.trim();
    if (t.startsWith("|")) t = t.slice(1);
    if (t.endsWith("|")) t = t.slice(0, -1);
    return t.split("|").map((c) => c.trim());
}

function tableAlignAttr(cell) {
    const c = cell.trim();
    if (c.startsWith(":") && c.endsWith(":")) return ' style="text-align:center"';
    if (c.endsWith(":")) return ' style="text-align:right"';
    return "";
}

/** 从 start 行开始渲染 GFM 表格,返回 HTML 与下一行下标。 */
function renderTable(lines, start) {
    const header = splitTableRow(lines[start]);
    const aligns = splitTableRow(lines[start + 1]).map(tableAlignAttr);
    const rows = [];
    let i = start + 2;
    while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        rows.push(splitTableRow(lines[i]));
        i += 1;
    }
    const th = header
        .map((c, idx) => `<th${aligns[idx] || ""}>${inlineFmt(c)}</th>`)
        .join("");
    const trs = rows.map((row) => {
        const tds = header
            .map((_, idx) => `<td${aligns[idx] || ""}>${inlineFmt(row[idx] || "")}</td>`)
            .join("");
        return `<tr>${tds}</tr>`;
    }).join("");
    const html = `<div class="md-table-wrap"><table class="md-table"><thead><tr>${th}</tr></thead>`
        + `<tbody>${trs}</tbody></table></div>`;
    return { html, next: i };
}

function renderMarkdown(md) {
    // 1. 提取代码块
    const segments = [];
    const parts = md.split(/```(\w*)\n([\s\S]*?)```/g);
    // parts: [text, lang, code, text, lang, code, ...]
    for (let i = 0; i < parts.length; i += 3) {
        const text = parts[i] || "";
        const lang = parts[i + 1];
        const code = parts[i + 2];
        if (text) segments.push({ type: "md", value: text });
        if (code !== undefined) segments.push({ type: "code", lang: lang || "", value: code });
    }

    return segments.map((seg) => {
        if (seg.type === "code") {
            const langTag = seg.lang ? `<span class="code-lang-tag">${escapeHtml(seg.lang)}</span>` : "";
            const hasLang = seg.lang ? " has-lang" : "";
            return `<div class="code-block-wrapper${hasLang}">${langTag}<button class="btn-copy-code" title="复制此代码块">⎘</button><pre><code>${escapeHtml(seg.value.replace(/\n$/, ""))}</code></pre></div>`;
        }
        return renderInline(seg.value);
    }).join("");
}

function renderInline(text) {
    // 按行处理,识别标题/列表/引用/段落
    const lines = text.split("\n");
    const out = [];
    let listType = null;   // "ul" | "ol"
    let listItems = [];
    let paragraph = [];

    function flushList() {
        if (listItems.length) {
            const tag = listType === "ol" ? "ol" : "ul";
            out.push(`<${tag}>${listItems.map((i) => `<li>${i}</li>`).join("")}</${tag}>`);
            listItems = [];
            listType = null;
        }
    }
    function flushParagraph() {
        if (paragraph.length) {
            out.push(`<p>${paragraph.join("<br>")}</p>`);
            paragraph = [];
        }
    }

    for (let i = 0; i < lines.length; i += 1) {
        const raw = lines[i];
        const line = raw.trimEnd();
        if (!line.trim()) { flushList(); flushParagraph(); continue; }

        // 表格:当前行含 | 且下一行是分隔行(兼容省略首尾竖线的写法)
        if (line.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
            flushList(); flushParagraph();
            const table = renderTable(lines, i);
            out.push(table.html);
            i = table.next - 1;
            continue;
        }

        // 标题
        let m;
        if ((m = line.match(/^###\s+(.*)$/))) {
            flushList(); flushParagraph();
            out.push(`<h3>${inlineFmt(m[1])}</h3>`);
        } else if ((m = line.match(/^##\s+(.*)$/))) {
            flushList(); flushParagraph();
            out.push(`<h2>${inlineFmt(m[1])}</h2>`);
        } else if ((m = line.match(/^#\s+(.*)$/))) {
            flushList(); flushParagraph();
            out.push(`<h1>${inlineFmt(m[1])}</h1>`);
        } else if ((m = line.match(/^>\s+(.*)$/))) {
            flushList(); flushParagraph();
            out.push(`<blockquote>${inlineFmt(m[1])}</blockquote>`);
        } else if ((m = line.match(/^\s*[-*]\s+(.*)$/))) {
            flushParagraph();
            if (listType && listType !== "ul") flushList();
            listType = "ul";
            listItems.push(inlineFmt(m[1]));
        } else if ((m = line.match(/^\s*\d+\.\s+(.*)$/))) {
            flushParagraph();
            if (listType && listType !== "ol") flushList();
            listType = "ol";
            listItems.push(inlineFmt(m[1]));
        } else {
            flushList();
            paragraph.push(inlineFmt(line.trim()));
        }
    }
    flushList();
    flushParagraph();
    return out.join("\n");
}

function inlineFmt(text) {
    return escapeHtml(text)
        .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
        .replace(/\*([^*]+)\*/g, "<em>$1</em>")
        .replace(/`([^`]+)`/g, "<code>$1</code>");
}

function escapeHtml(s) {
    // 同时转义引号:该函数既用于文本节点,也用于 data-* 属性,漏转义引号可被属性注入
    return s
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}
