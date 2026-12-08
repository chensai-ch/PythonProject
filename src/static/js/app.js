// AI 编程助手 - 前端逻辑
// 当前对接 /api/analyze(stub),后续接入真实 LLM 无需改前端

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

// ---------- 访问令牌(可选) ----------
// 服务端设置 API_AUTH_TOKEN 后,用 /?token=xxx 打开页面。
// 令牌存入 sessionStorage 并自动附加到所有 fetch / SSE 请求;随后从地址栏移除,避免截图或复制泄露。
const AUTH_TOKEN = (() => {
    let token = "";
    try {
        const params = new URLSearchParams(location.search);
        const fromUrl = params.get("token");
        if (fromUrl) {
            token = fromUrl;
            sessionStorage.setItem("api_token", token);
            params.delete("token");
            const qs = params.toString();
            history.replaceState(null, "", location.pathname + (qs ? "?" + qs : "") + location.hash);
        } else {
            token = sessionStorage.getItem("api_token") || "";
        }
    } catch (e) {
        // sessionStorage 不可用(隐私模式等)时降级为无令牌
    }
    return token;
})();

if (AUTH_TOKEN) {
    const _fetch = window.fetch.bind(window);
    window.fetch = (input, init = {}) => {
        const headers = new Headers(init.headers || {});
        if (!headers.has("X-API-Token")) headers.set("X-API-Token", AUTH_TOKEN);
        return _fetch(input, { ...init, headers });
    };

    // EventSource 不能设置自定义请求头,只能把令牌放进查询参数
    const _EventSource = window.EventSource;
    window.EventSource = function (url, cfg) {
        const u = new URL(url, location.origin);
        if (!u.searchParams.has("token")) u.searchParams.set("token", AUTH_TOKEN);
        return new _EventSource(u.toString(), cfg);
    };
    window.EventSource.prototype = _EventSource.prototype;
    window.EventSource.CONNECTING = _EventSource.CONNECTING;
    window.EventSource.OPEN = _EventSource.OPEN;
    window.EventSource.CLOSED = _EventSource.CLOSED;
}

const state = {
    mode: "explain",
    languages: [],
    lastMarkdown: "",   // 保存最近一次分析结果,供复制使用
    savedDraftCode: "", // 最近一次写进 localStorage 的代码快照,用于未保存检测
    resultByMode: {},   // 每个模式各自的结果缓存,切换界面时互不覆盖
    lastSnippet: "",    // 片段弹窗当前展示的原文,供复制使用
    currentTask: null,  // 进行中的任务 {id, controller, cancelled},用于取消与丢弃迟到结果
    kbSources: [],      // 知识库文档摘要,用于上传前的覆盖确认
};

// 刷新前的运行标记:只用于提示“无法恢复”,不保存中间结果
const RUNNING_KEY = "code_assistant_running_task";

function newTaskId() {
    try {
        if (window.crypto && typeof crypto.randomUUID === "function") return crypto.randomUUID();
    } catch {}
    return "t-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8);
}

function clearRunningMarker() {
    try { localStorage.removeItem(RUNNING_KEY); } catch {}
}

const MODE_LABELS = {
    explain: "解释代码",
    bugs: "查找 Bug",
    tests: "生成测试",
    convert: "代码转语言",
};

// 每个模式对应一个独立界面:标题、提示、按钮、占位文案都不同,
// 切换时输入框内容保留(代码自然继承到上一个界面)
const MODE_META = {
    explain: {
        inputTitle: "解释代码 · 代码输入",
        outputTitle: "解释结果",
        hint: "逐段说明代码逻辑、关键数据流与潜在风险。",
        sampleLabel: "解释：Python 函数",
        button: "开始解释",
        pending: "AI 正在解释代码…",
        placeholder: "粘贴需要解释的代码,点击「开始解释」",
        tip: "将按段落说明职责、执行流程与注意事项",
        icon: "📖",
    },
    bugs: {
        inputTitle: "查找 Bug · 代码输入",
        outputTitle: "Bug 分析结果",
        hint: "检查边界条件、空指针、并发与逻辑错误,并给出修复建议。",
        sampleLabel: "查 Bug：空指针风险",
        button: "开始查 Bug",
        pending: "AI 正在排查 Bug…",
        placeholder: "粘贴可疑代码,点击「开始查 Bug」",
        tip: "将列出问题位置、成因与修复建议",
        icon: "🐞",
    },
    tests: {
        inputTitle: "生成测试 · 代码输入",
        outputTitle: "测试建议",
        hint: "根据函数签名生成正常、边界与异常路径的测试用例。",
        sampleLabel: "测试：排序函数",
        button: "生成测试",
        pending: "AI 正在生成测试用例…",
        placeholder: "粘贴待测代码,点击「生成测试」",
        tip: "将给出测试用例、断言与边界条件说明",
        icon: "🧪",
    },
    convert: {
        inputTitle: "代码转语言 · 代码输入",
        outputTitle: "转换结果",
        hint: "把代码按目标语言的惯用写法重写,并保持原有行为。",
        sampleLabel: "转换：Java→Python",
        button: "开始转换",
        pending: "AI 正在转换代码…",
        placeholder: "粘贴源代码并选择目标语言,点击「开始转换」",
        tip: "将输出目标语言代码,并说明差异与注意事项",
        icon: "🔁",
    },
};

// 预设代码示例:每种模式一段典型代码
const CODE_SAMPLES = {
    explain: {
        language: "Python",
        target: null,
        code: `def fibonacci(n):
    """返回前 n 个斐波那契数。"""
    if n <= 0:
        return []
    elif n == 1:
        return [0]
    seq = [0, 1]
    for i in range(2, n):
        seq.append(seq[-1] + seq[-2])
    return seq

result = fibonacci(10)
print(result)`,
    },
    bugs: {
        language: "JavaScript",
        target: null,
        code: `function getUserAge(user) {
    var age = user.age;
    if (age = null) {
        return "年龄未知";
    }
    return age + "岁";
}

var users = [null, {age: 25}, {age: undefined}];
users.forEach(function(u) {
    console.log(getUserAge(u));
});`,
    },
    tests: {
        language: "Python",
        target: null,
        code: `def is_palindrome(s):
    """判断字符串是否为回文。"""
    s = s.lower().replace(" ", "")
    return s == s[::-1]

def merge_sorted(a, b):
    """合并两个有序列表。"""
    result = []
    i, j = 0, 0
    while i < len(a) and j < len(b):
        if a[i] <= b[j]:
            result.append(a[i])
            i += 1
        else:
            result.append(b[j])
            j += 1
    result.extend(a[i:])
    result.extend(b[j:])
    return result`,
    },
    convert: {
        language: "Java",
        target: "Python",
        code: `public class Calculator {
    private double result;

    public Calculator() {
        this.result = 0.0;
    }

    public double add(double a, double b) {
        result = a + b;
        return result;
    }

    public double multiply(double a, double b) {
        result = a * b;
        return result;
    }

    public double getResult() {
        return result;
    }
}`,
    },
};

// ---------- 初始化 ----------
async function init() {
    initTheme();
    await loadBootstrap();   // 语言列表 + 统计合并为一次请求
    bindEvents();
    initFontSize();
    initZoomSettings();
    initWheelZoom();
    selectMode(state.mode);   // 初始化界面文案与控件可见性
    loadDraft();   // 语言列表就绪后恢复草稿
    checkInterruptedTask();   // 刷新前有未完成任务时提示重新提交
    updateLineCount();
}

/** 刷新会导致进行中的任务丢失:明确提示不可恢复,而不是假装继续。 */
function checkInterruptedTask() {
    let raw;
    try { raw = localStorage.getItem(RUNNING_KEY); } catch { return; }
    if (!raw) return;
    clearRunningMarker();
    let data = {};
    try { data = JSON.parse(raw) || {}; } catch {}
    const label = MODE_LABELS[data.mode] || data.mode || "分析";
    setStatus("上次任务因刷新中断,无法恢复,请重新提交", "error");
    $("#output").insertAdjacentHTML("afterbegin",
        `<div class="warn-banner">检测到刷新前未完成的${escapeHtml(label)}任务。` +
        `当前版本不保存进行中的任务,刷新后无法恢复进度与中间结果,请重新提交。</div>`);
}

// ---------- 草稿自动保存 ----------
const DRAFT_KEY = "code_assistant_draft";
let _draftTimer = null;

function saveDraft() {
    clearTimeout(_draftTimer);
    _draftTimer = setTimeout(() => {
        try {
            const data = {
                code: $("#code-input").value,
                mode: state.mode,
                language: $("#language").value,
                target_language: $("#target-language").value,
            };
            localStorage.setItem(DRAFT_KEY, JSON.stringify(data));
            state.savedDraftCode = data.code;   // 同步为已保存快照
        } catch {}
    }, 400);
}

function loadDraft() {
    try {
        const raw = localStorage.getItem(DRAFT_KEY);
        if (!raw) return;
        const d = JSON.parse(raw);
        if (!d || !d.code || !d.code.trim()) return;
        $("#code-input").value = d.code;
        if (d.mode && MODE_LABELS[d.mode]) selectMode(d.mode);
        if (d.language && state.languages.includes(d.language)) $("#language").value = d.language;
        if (d.mode === "convert" && d.target_language) $("#target-language").value = d.target_language;
        state.savedDraftCode = d.code;   // 恢复后以快照为基准
        setStatus("已恢复上次未完成的草稿", "ok");
    } catch {}
}

function clearDraft() {
    try { localStorage.removeItem(DRAFT_KEY); } catch {}
}

// ---------- 专注模式 ----------
function toggleFocus() {
    const on = $(".workspace").classList.toggle("focus-mode");
    $("#focus-btn").classList.toggle("active", on);
    setStatus(on ? "已进入专注模式 · 输出面板已隐藏" : "已退出专注模式", "ok");
    $("#code-input").focus();
}

// ---------- 编辑器字号调节 ----------
const FONT_KEY = "code_assistant_fontsize";
const FONT_MIN = 11, FONT_MAX = 24;
let editorFontSize = 13;

function setEditorFontSize(px, announce = false) {
    editorFontSize = Math.min(FONT_MAX, Math.max(FONT_MIN, px));
    document.documentElement.style.setProperty("--editor-font-size", editorFontSize + "px");
    $("#font-size-label").textContent = editorFontSize;
    try { localStorage.setItem(FONT_KEY, String(editorFontSize)); } catch {}
    if (announce) setStatus(`编辑器字号 ${editorFontSize}px`, "ok");
}

function initFontSize() {
    let saved = 13;
    try { saved = parseInt(localStorage.getItem(FONT_KEY) || "13", 10) || 13; } catch {}
    setEditorFontSize(saved);
}

// ---------- 输出字号 / 界面缩放(Ctrl+滚轮) ----------
const OUTPUT_FONT_KEY = "code_assistant_output_fontsize";
const UI_ZOOM_KEY = "code_assistant_ui_zoom";
const OUTPUT_FONT_MIN = 11, OUTPUT_FONT_MAX = 22, OUTPUT_FONT_DEFAULT = 14;
const UI_ZOOM_MIN = 0.8, UI_ZOOM_MAX = 1.5, UI_ZOOM_STEP = 0.1;

let outputFontSize = OUTPUT_FONT_DEFAULT;
let uiZoom = 1;

function setOutputFontSize(px, announce = false) {
    outputFontSize = Math.min(OUTPUT_FONT_MAX, Math.max(OUTPUT_FONT_MIN, px));
    document.documentElement.style.setProperty("--output-font-size", outputFontSize + "px");
    try { localStorage.setItem(OUTPUT_FONT_KEY, String(outputFontSize)); } catch {}
    if (announce) setStatus(`输出字号 ${outputFontSize}px`, "ok");
}

/** 缩放整个界面:transform 等比缩放,宽高反向补偿以铺满视口,避免工具栏被裁切。 */
function setUiZoom(scale, announce = false) {
    // 四舍五入到 2 位,避免 0.1 反复累加产生浮点误差
    uiZoom = Math.round(Math.min(UI_ZOOM_MAX, Math.max(UI_ZOOM_MIN, scale)) * 100) / 100;
    const shell = $(".app-shell");
    if (shell) {
        if (uiZoom === 1) {
            shell.style.transform = "";
            shell.style.width = "";
            shell.style.height = "";
        } else {
            shell.style.transform = `scale(${uiZoom})`;
            shell.style.width = `${100 / uiZoom}%`;
            shell.style.height = `${100 / uiZoom}%`;
        }
    }
    try { localStorage.setItem(UI_ZOOM_KEY, String(uiZoom)); } catch {}
    if (announce) setStatus(`界面缩放 ${Math.round(uiZoom * 100)}%`, "ok");
}

function initZoomSettings() {
    let savedFont = OUTPUT_FONT_DEFAULT;
    let savedZoom = 1;
    try { savedFont = parseInt(localStorage.getItem(OUTPUT_FONT_KEY) || "", 10) || OUTPUT_FONT_DEFAULT; } catch {}
    try { savedZoom = parseFloat(localStorage.getItem(UI_ZOOM_KEY) || "") || 1; } catch {}
    setOutputFontSize(savedFont);
    setUiZoom(savedZoom);
}

/** Ctrl+滚轮:输入区调编辑器字号、输出区调输出字号、其余区域缩放整个界面。 */
function initWheelZoom() {
    let acc = 0;
    let resetTimer = null;
    document.addEventListener("wheel", (e) => {
        if (!e.ctrlKey || e.deltaY === 0) return;
        e.preventDefault();   // 阻止浏览器整页缩放,统一走有上下限的应用内缩放
        const dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;   // 兼容按行滚动的浏览器
        acc += dy;
        clearTimeout(resetTimer);
        resetTimer = setTimeout(() => { acc = 0; }, 200);
        if (Math.abs(acc) < 40) return;   // 触控板细碎滚动先累积到阈值,再走一步
        const dir = acc < 0 ? 1 : -1;
        acc = 0;
        const target = e.target instanceof Element ? e.target : null;
        if (target && target.closest(".panel-input")) {
            setEditorFontSize(editorFontSize + dir, true);
        } else if (target && target.closest(".panel-output")) {
            setOutputFontSize(outputFontSize + dir, true);
        } else {
            setUiZoom(uiZoom + dir * UI_ZOOM_STEP, true);
        }
    }, { passive: false });
}

// ---------- 结果区搜索高亮 ----------
const searchState = { hits: [], activeIdx: -1 };

function clearSearchHighlights() {
    $$("#output mark.search-hit").forEach((mark) => {
        const parent = mark.parentNode;
        parent.replaceChild(document.createTextNode(mark.textContent), mark);
        parent.normalize();   // 合并相邻文本节点
    });
    searchState.hits = [];
    searchState.activeIdx = -1;
    $("#search-count").textContent = "";
}

function doSearch(query) {
    clearSearchHighlights();
    if (!query) return;
    const out = $("#output");
    const q = query.toLowerCase();
    // TreeWalker 遍历所有文本节点,跳过代码块按钮等
    const walker = document.createTreeWalker(out, NodeFilter.SHOW_TEXT, {
        acceptNode: (node) => {
            if (!node.nodeValue.toLowerCase().includes(q)) return NodeFilter.FILTER_REJECT;
            if (node.parentElement.closest("button, script, style")) return NodeFilter.FILTER_REJECT;
            return NodeFilter.FILTER_ACCEPT;
        },
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    // 逆序处理避免索引偏移
    for (let i = nodes.length - 1; i >= 0; i--) {
        const node = nodes[i];
        const text = node.nodeValue;
        const lower = text.toLowerCase();
        const frag = document.createDocumentFragment();
        let pos = 0, idx;
        while ((idx = lower.indexOf(q, pos)) !== -1) {
            if (idx > pos) frag.appendChild(document.createTextNode(text.slice(pos, idx)));
            const mark = document.createElement("mark");
            mark.className = "search-hit";
            mark.textContent = text.slice(idx, idx + query.length);
            frag.appendChild(mark);
            pos = idx + query.length;
        }
        frag.appendChild(document.createTextNode(text.slice(pos)));
        node.parentNode.replaceChild(frag, node);
    }
    searchState.hits = Array.from($$("#output mark.search-hit"));
    if (searchState.hits.length > 0) {
        activateHit(0);
    } else {
        $("#search-count").textContent = "0";
    }
}

function activateHit(idx) {
    if (searchState.hits.length === 0) return;
    searchState.hits.forEach((m) => m.classList.remove("active"));
    searchState.activeIdx = (idx + searchState.hits.length) % searchState.hits.length;
    const mark = searchState.hits[searchState.activeIdx];
    mark.classList.add("active");
    mark.scrollIntoView({ block: "center", behavior: "smooth" });
    $("#search-count").textContent = `${searchState.activeIdx + 1}/${searchState.hits.length}`;
}

function navSearch(dir) {
    if (searchState.hits.length === 0) return;
    activateHit(searchState.activeIdx + dir);
}

/** 首屏初始化:语言列表与统计一次取回,减少公网隧道下的往返次数。 */
async function loadBootstrap() {
    try {
        const res = await fetch("/api/bootstrap");
        const data = await res.json();
        state.languages = data.languages || [];
        fillSelect($("#language"), state.languages, "auto");
        // 目标语言下拉不包含 auto
        fillSelect($("#target-language"), state.languages.filter((l) => l !== "auto"), "Python");
        renderStats(data.stats || {});
    } catch (e) {
        setStatus(`初始化失败: ${e.message}`, "error");
    }
}

function fillSelect(sel, items, defaultValue) {
    sel.innerHTML = "";
    items.forEach((item) => {
        const opt = document.createElement("option");
        opt.value = item;
        opt.textContent = item;
        if (item === defaultValue) opt.selected = true;
        sel.appendChild(opt);
    });
}

// ---------- 事件绑定 ----------
function bindEvents() {
    // 模式切换
    $$(".mode").forEach((btn) => {
        btn.addEventListener("click", () => { selectMode(btn.dataset.mode); saveDraft(); });
    });

    // 输入计数 + 草稿保存
    $("#code-input").addEventListener("input", () => { updateLineCount(); saveDraft(); });
    $("#language").addEventListener("change", saveDraft);
    $("#target-language").addEventListener("change", saveDraft);

    // 滚动同步:行号栏跟随 textarea 滚动
    $("#code-input").addEventListener("scroll", () => {
        $("#line-numbers").scrollTop = $("#code-input").scrollTop;
    });

    // Tab 键缩进(而非失焦)
    $("#code-input").addEventListener("keydown", (e) => {
        if (e.key === "Tab") {
            e.preventDefault();
            const ta = e.target;
            const start = ta.selectionStart;
            const end = ta.selectionEnd;
            ta.value = ta.value.slice(0, start) + "    " + ta.value.slice(end);
            ta.selectionStart = ta.selectionEnd = start + 4;
            updateLineCount();
        }
    });

    // Ctrl/Cmd + Enter 提交
    $("#code-input").addEventListener("keydown", (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
            e.preventDefault();
            submit();
        }
    });

    $("#analyze-btn").addEventListener("click", submit);
    $("#cancel-btn").addEventListener("click", cancelTask);
    $("#clear-btn").addEventListener("click", clearAll);
    $("#copy-btn").addEventListener("click", copyResult);
    $("#download-btn").addEventListener("click", downloadResult);
    $("#sample-select").addEventListener("change", loadSample);
    $("#theme-btn").addEventListener("click", toggleTheme);
    // 弹窗统一绑定:打开按钮 + 关闭按钮 + 点击遮罩关闭
    bindModal("#help-modal", "#help-btn", "#help-close", showHelp, hideHelp);
    bindModal("#kb-modal", "#kb-btn", "#kb-close", openKbModal);
    bindModal("#history-modal", "#history-btn", "#history-close", openHistoryModal);
    bindModal("#agent-modal", "#agent-btn", "#agent-close", openAgentModal, closeAgentModal);
    bindModal("#llm-modal", "#llm-btn", "#llm-close", openLlmModal);
    // 来源标签弹窗(无触发按钮,只绑定关闭与遮罩)
    bindDismiss("#rag-modal", "#rag-close");
    bindDismiss("#kb-doc-modal", "#kb-doc-close");
    $("#rag-copy").addEventListener("click", async () => {
        if (!state.lastSnippet) return;
        const ok = await copyText(state.lastSnippet);
        setStatus(ok ? "已复制片段原文" : "复制失败,请手动选择文本", ok ? "ok" : "error");
    });
    // 结果区来源标签与人工接力按钮都是动态渲染的,用事件委托
    $("#output").addEventListener("click", (e) => {
        const tag = e.target.closest(".rag-source-tag");
        if (tag) {
            showRagSnippet(Number(tag.dataset.ragIndex));
            return;
        }
        const actionBtn = e.target.closest("[data-verify-action]");
        if (actionBtn) handleVerifyAction(actionBtn.dataset.verifyAction);
    });
    bindLlmSettingsEvents();
    // Esc 关闭弹窗(Agent 需要先断流)
    document.addEventListener("keydown", (e) => {
        if (e.key !== "Escape") return;
        if (!$("#agent-modal").hidden) {
            closeAgentModal();
            return;
        }
        hideHelp();
        closeModal("#kb-modal");
        closeModal("#history-modal");
        closeModal("#llm-modal");
        closeModal("#rag-modal");
        closeModal("#kb-doc-modal");
    });
    $("#kb-upload-btn").addEventListener("click", () => $("#kb-file").click());
    $("#kb-file").addEventListener("change", onKbFileSelected);
    $("#kb-confirm-btn").addEventListener("click", uploadKbFile);
    $("#kb-search-btn").addEventListener("click", searchKb);
    $("#kb-query").addEventListener("keydown", (e) => {
        if (e.key === "Enter") searchKb();
    });
    // Agent 面板内部控件(弹窗开合由 bindModal 统一处理)
    bindAgentEvents();
    // 专注模式
    $("#focus-btn").addEventListener("click", toggleFocus);
    // 字号调节
    $("#font-dec").addEventListener("click", () => setEditorFontSize(editorFontSize - 1));
    $("#font-inc").addEventListener("click", () => setEditorFontSize(editorFontSize + 1));
    // 结果区搜索
    let searchTimer = null;
    $("#search-input").addEventListener("input", (e) => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => doSearch(e.target.value.trim()), 200);
    });
    $("#search-input").addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); navSearch(e.shiftKey ? -1 : 1); }
    });
    $("#search-prev").addEventListener("click", () => navSearch(-1));
    $("#search-next").addEventListener("click", () => navSearch(1));
    $("#history-clear-btn").addEventListener("click", clearHistory);
    // 输出区代码块复制(事件委托,支持动态渲染内容)
    $("#output").addEventListener("click", (e) => {
        const btn = e.target.closest(".btn-copy-code");
        if (btn) copyCodeBlock(btn);
    });
    // 关闭/刷新时未保存提示(同步检查 localStorage 与当前值的差异)
    window.addEventListener("beforeunload", (e) => {
        const current = $("#code-input").value;
        try {
            const raw = localStorage.getItem(DRAFT_KEY);
            const saved = raw ? JSON.parse(raw).code || "" : "";
            if (current !== saved && (current || saved)) {
                e.preventDefault();
                e.returnValue = "";   // 触发浏览器原生弹窗
            }
        } catch {}
    });
}

function selectMode(mode) {
    const meta = MODE_META[mode];
    if (!meta) return;
    state.mode = mode;
    $$(".mode").forEach((b) => {
        b.classList.toggle("active", b.dataset.mode === mode);
        b.setAttribute("aria-selected", String(b.dataset.mode === mode));
    });
    // convert 模式才显示目标语言
    $("#target-field").hidden = mode !== "convert";
    // 切换到该模式专属界面:标题/提示/按钮文案/示例都随之变化
    $("#input-title").textContent = meta.inputTitle;
    $("#output-title").textContent = meta.outputTitle;
    $("#mode-hint").textContent = meta.hint;
    $(".btn-label").textContent = meta.button;
    // 示例下拉只保留当前界面对应的示例,避免所有功能挤在一处
    $("#sample-select").innerHTML = `
        <option value="">— 选择示例 —</option>
        <option value="${mode}">${escapeHtml(meta.sampleLabel)}</option>`;

    // 恢复本界面上次的结果;没有则显示本界面的占位说明。
    // 代码输入框不随界面切换清空,上一界面的代码会直接继承过来。
    const cached = state.resultByMode[mode];
    if (cached) {
        paintResult(cached.markdown, cached.elapsedMs, cached.ragSources, cached.precheck);
    } else {
        renderPlaceholder();
    }
}

// ---------- 加载预设示例 ----------
function loadSample(e) {
    const key = e.target.value;
    if (!key) return;
    const sample = CODE_SAMPLES[key];
    if (!sample) return;
    // 切换界面时清掉该示例模式的旧结果
    delete state.resultByMode[key];
    // 切换到对应模式
    selectMode(key);
    // 填入代码
    $("#code-input").value = sample.code;
    updateLineCount();
    // 设置语言
    $("#language").value = sample.language;
    // convert 模式设置目标语言
    if (key === "convert" && sample.target) {
        $("#target-language").value = sample.target;
    }
    setStatus(`已加载示例: ${MODE_LABELS[key]}`, "ok");
    // 重置下拉框,方便再次选择同一项
    e.target.value = "";
    saveDraft();
    $("#code-input").focus();
}

// ---------- 主题切换 ----------
function initTheme() {
    var m = document.cookie.match(/(?:^|;\s*)theme=(dark|light)/);
    var t = m ? m[1] : "dark";
    document.documentElement.setAttribute("data-app-theme", t);
}

function toggleTheme() {
    const current = document.documentElement.getAttribute("data-app-theme") || "dark";
    const next = current === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-app-theme", next);
    document.cookie = "theme=" + next + ";path=/;max-age=31536000";
    setStatus(next === "light" ? "已切换到浅色主题" : "已切换到深色主题", "ok");
}

// ---------- 知识库管理 ----------
async function openKbModal() {
    openModal("#kb-modal");
    await refreshKb();
}

/** 一次请求同时刷新统计与文档列表(此前统计/列表各拉一次 /sources)。 */
async function refreshKb() {
    try {
        const res = await fetch("/api/rag/sources");
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        state.kbSources = data.sources || [];
        $("#kb-total-sources").textContent = data.total_sources;
        $("#kb-total-chunks").textContent = data.total_chunks;
        $("#kb-total-chars").textContent = (data.total_chars || 0).toLocaleString();
        renderKbSources(data);
    } catch (e) {
        $("#kb-sources").innerHTML = `<p class="kb-empty">加载失败:${escapeHtml(e.message)}</p>`;
    }
}

/** 绑定无触发按钮的弹窗:关闭按钮 + 点击遮罩关闭。 */
function bindDismiss(modalSel, closeSel) {
    $(closeSel).addEventListener("click", () => closeModal(modalSel));
    $(modalSel).addEventListener("click", (e) => {
        if (e.target === $(modalSel)) closeModal(modalSel);
    });
}

/** 列表行点击/键盘(Enter、空格)均可打开详情。 */
function bindRowOpen(el, fn) {
    el.addEventListener("click", fn);
    el.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            fn();
        }
    });
}


function renderKbSources(data) {
    const box = $("#kb-sources");
    if (!data.sources || data.sources.length === 0) {
        box.innerHTML = '<p class="kb-empty">暂无文档</p>';
        return;
    }
    box.innerHTML = data.sources.map(s => `
            <div class="kb-source-item kb-clickable" data-source="${escapeHtml(s.source)}"
                 tabindex="0" role="button" title="点击查看该文档的全部片段">
                <span>
                    <span class="kb-source-name">${escapeHtml(s.source)}</span>
                    <span class="kb-source-tag ${s.from_builtin ? 'kb-tag-builtin' : 'kb-tag-extra'}">
                        ${s.from_builtin ? '内置' : '上传'}
                    </span>
                </span>
                <span class="kb-source-right">
                    <span class="kb-source-meta">${s.chunk_count} 片段 · ${s.char_count} 字符</span>
                    ${s.from_builtin ? '' : `<button class="kb-del" data-source="${escapeHtml(s.source)}" title="删除此文档">✕</button>`}
                </span>
            </div>
        `).join("");
    box.querySelectorAll(".kb-source-item").forEach(item => {
        bindRowOpen(item, () => showKbSource(item.dataset.source));
    });
    box.querySelectorAll(".kb-del").forEach(btn => {
        btn.addEventListener("click", (e) => {
            e.stopPropagation();   // 删除按钮不应同时打开详情
            deleteKbSource(btn.dataset.source);
        });
    });
}

/** 点击文档列表:拉取该文档全部片段并弹窗展示。 */
async function showKbSource(source) {
    openModal("#kb-doc-modal");
    $("#kb-doc-title").textContent = source;
    $("#kb-doc-meta").textContent = "加载中…";
    $("#kb-doc-chunks").innerHTML = '<p class="kb-empty">加载中...</p>';
    try {
        const res = await fetch(`/api/rag/sources/${encodeURIComponent(source)}/chunks`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        $("#kb-doc-meta").textContent = `${data.total} 个片段 · 共 ${data.chars} 字符`;
        $("#kb-doc-chunks").innerHTML = data.chunks.map((c, i) => `
            <details class="kb-doc-chunk"${i === 0 ? " open" : ""}>
                <summary class="kb-doc-chunk-head">
                    <span>片段 #${escapeHtml(String(c.chunk_id))}${c.section ? " · " + escapeHtml(c.section) : ""}</span>
                    <span>${c.char_count} 字符</span>
                </summary>
                <div class="kb-doc-chunk-body">${renderMarkdown(c.content)}</div>
            </details>
        `).join("");
    } catch (e) {
        $("#kb-doc-meta").textContent = "";
        $("#kb-doc-chunks").innerHTML = `<p class="kb-empty">加载失败:${escapeHtml(e.message)}</p>`;
    }
}

async function deleteKbSource(source) {
    if (!confirm(`确定删除文档「${source}」?此操作不可撤销。`)) return;
    try {
        const res = await fetch(`/api/rag/sources/${encodeURIComponent(source)}`, { method: "DELETE" });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            setStatus(`删除失败: ${err.detail || res.status}`, "error");
            return;
        }
        setStatus(`已删除文档「${source}」`, "ok");
        await refreshKb();
    } catch (e) {
        setStatus(`删除失败: ${e.message}`, "error");
    }
}

function onKbFileSelected(e) {
    const f = e.target.files[0];
    if (f) {
        if (f.size > 1024 * 1024) {
            $("#kb-filename").textContent = f.name + " (超过 1MB 上限)";
            $("#kb-confirm-btn").disabled = true;
            setStatus("文件过大,最大支持 1MB", "error");
            return;
        }
        $("#kb-filename").textContent = f.name + ` (${f.size} 字节)`;
        $("#kb-confirm-btn").disabled = false;
    } else {
        $("#kb-filename").textContent = "未选择";
        $("#kb-confirm-btn").disabled = true;
    }
}

async function uploadKbFile() {
    const fileInput = $("#kb-file");
    const file = fileInput.files[0];
    if (!file) return;
    // 覆盖确认:上传同名文档会替换原有片段,先明确告知对象与影响;取消则不发送请求
    const rawStem = file.name.replace(/\.[^.]+$/, "");
    const existing = (state.kbSources || []).find(
        (s) => s.source.toLowerCase() === rawStem.toLowerCase()
    );
    if (existing) {
        const ok = confirm(
            `文档「${existing.source}」已存在。继续上传会覆盖其 ${existing.chunk_count} 个片段,原内容不可恢复。确定覆盖?`
        );
        if (!ok) {
            setStatus("已取消上传,原文档保持不变", "ok");
            return;
        }
    }
    const fd = new FormData();
    fd.append("file", file);
    try {
        $("#kb-confirm-btn").disabled = true;
        $("#kb-confirm-btn").textContent = "上传中...";
        const res = await fetch("/api/rag/upload", { method: "POST", body: fd });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || `HTTP ${res.status}`);
        }
        const data = await res.json();
        setStatus(`✅ 已上传 ${data.source}:+${data.new_chunks} 片段,共 ${data.total_sources} 文档`, "ok");
        // 重置
        $("#kb-file").value = "";
        $("#kb-filename").textContent = "未选择";
        $("#kb-confirm-btn").disabled = true;
        $("#kb-confirm-btn").textContent = "上传";
        // 刷新
        await refreshKb();
    } catch (e) {
        setStatus(`上传失败:${e.message}`, "error");
        $("#kb-confirm-btn").textContent = "上传";
        $("#kb-confirm-btn").disabled = false;
    }
}

async function searchKb() {
    const query = $("#kb-query").value.trim();
    if (!query) return;
    try {
        $("#kb-results").innerHTML = '<p class="kb-empty">检索中...</p>';
        const res = await fetch("/api/rag/retrieve", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ query, top_k: 5 }),
        });
        const data = await res.json();
        const box = $("#kb-results");
        if (!data.results || data.results.length === 0) {
            box.innerHTML = `<p class="kb-empty">未找到相关片段(共 ${data.total_chunks} 个片段)</p>`;
            return;
        }
        const results = data.results;
        box.innerHTML = results.map((r, i) => {
            const preview = r.content.length > 120 ? r.content.slice(0, 120) + " …" : r.content;
            return `
            <div class="kb-result-item kb-clickable" data-result-index="${i}" title="点击查看完整片段"
                 tabindex="0" role="button">
                <div class="kb-result-head">
                    <span>[${escapeHtml(r.source)}] 片段${escapeHtml(String(r.chunk_id))}${r.section ? ' · ' + escapeHtml(r.section) : ''}</span>
                    <span class="kb-result-score">score=${escapeHtml(String(r.score))}</span>
                </div>
                <div class="kb-result-content">${escapeHtml(preview)}</div>
                ${r.matched_terms && r.matched_terms.length ? `<div class="kb-match-terms">匹配词:${escapeHtml(r.matched_terms.join(', '))}</div>` : ''}
            </div>`;
        }).join("");
        box.querySelectorAll(".kb-result-item").forEach(item => {
            bindRowOpen(item, () => showSnippet(results[Number(item.dataset.resultIndex)]));
        });
    } catch (e) {
        $("#kb-results").innerHTML = `<p class="kb-empty">检索失败:${escapeHtml(e.message)}</p>`;
    }
}
// ---------- 历史记录(localStorage) ----------
const HISTORY_KEY = "code_assistant_history";
const HISTORY_MAX = 20;

function loadHistory() {
    try {
        const raw = localStorage.getItem(HISTORY_KEY);
        const list = raw ? JSON.parse(raw) : [];
        return Array.isArray(list) ? list : [];
    } catch {
        return [];
    }
}

function saveHistory(list) {
    try {
        localStorage.setItem(HISTORY_KEY, JSON.stringify(list));
    } catch (e) {
        // 存储超限等异常时静默失败,不影响主流程
    }
}

function addHistory(entry) {
    const list = loadHistory();
    list.unshift(entry);           // 最新在前
    if (list.length > HISTORY_MAX) list.length = HISTORY_MAX;
    saveHistory(list);
}

function formatHistoryTime(ts) {
    const d = new Date(ts);
    const p = (n) => String(n).padStart(2, "0");
    return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function openHistoryModal() {
    openModal("#history-modal");
    renderHistory();
}

function renderHistory() {
    const list = loadHistory();
    $("#history-count").textContent = `${list.length} 条记录`;
    const box = $("#history-list");
    if (list.length === 0) {
        box.innerHTML = '<p class="kb-empty">暂无历史记录,完成一次分析后自动保存</p>';
        return;
    }
    box.innerHTML = list.map((h) => {
        const firstLine = (h.code || "").split("\n").find((l) => l.trim()) || "(空代码)";
        const langText = h.mode === "convert" && h.target_language
            ? `${h.language} → ${h.target_language}`
            : h.language;
        return `
        <div class="history-item" data-id="${h.id}">
            <div class="history-item-head">
                <div class="history-item-title">
                    <span class="history-mode-tag">${MODE_LABELS[h.mode] || h.mode}</span>
                    <span class="history-lang">${escapeHtml(langText || "")}</span>
                </div>
                <div class="history-item-actions">
                    <span class="history-time">${formatHistoryTime(h.ts)}</span>
                    <button class="history-del" data-id="${h.id}" title="删除此条">✕</button>
                </div>
            </div>
            <div class="history-preview">${escapeHtml(firstLine.slice(0, 80))}</div>
        </div>`;
    }).join("");
    // 点击查看,点 ✕ 删除
    box.querySelectorAll(".history-item").forEach((el) => {
        el.addEventListener("click", () => viewHistoryItem(el.dataset.id));
    });
    box.querySelectorAll(".history-del").forEach((el) => {
        el.addEventListener("click", (e) => {
            e.stopPropagation();
            deleteHistoryItem(el.dataset.id);
        });
    });
}

function viewHistoryItem(id) {
    const h = loadHistory().find((x) => String(x.id) === String(id));
    if (!h) return;
    // 回填模式与语言
    selectMode(h.mode);
    if (h.language && state.languages.includes(h.language)) {
        $("#language").value = h.language;
    }
    if (h.mode === "convert" && h.target_language) {
        $("#target-language").value = h.target_language;
    }
    // 回填代码与结果
    $("#code-input").value = h.code || "";
    updateLineCount();
    state.pendingHistory = null;   // 回看历史不重复入库
    renderResult(h.result || "", h.elapsed_ms || 0);
    closeModal("#history-modal");
    saveDraft();   // 回填内容同步为草稿
    setStatus(`已加载历史记录 · ${MODE_LABELS[h.mode] || h.mode}`, "ok");
}

function deleteHistoryItem(id) {
    const list = loadHistory().filter((x) => String(x.id) !== String(id));
    saveHistory(list);
    renderHistory();
}

function clearHistory() {
    saveHistory([]);
    renderHistory();
    setStatus("历史记录已清空", "ok");
}

// ---------- 弹窗通用 ----------
function openModal(sel) {
    $(sel).hidden = false;
}
function closeModal(sel) {
    $(sel).hidden = true;
}

/** 统一绑定弹窗:打开按钮、关闭按钮、点击遮罩;onOpen/onClose 可注入额外逻辑。 */
function bindModal(modalSel, openSel, closeSel, onOpen, onClose) {
    const open = onOpen || (() => openModal(modalSel));
    const close = onClose || (() => closeModal(modalSel));
    $(openSel).addEventListener("click", open);
    $(closeSel).addEventListener("click", close);
    $(modalSel).addEventListener("click", (e) => {
        if (e.target === $(modalSel)) close();
    });
}

function showHelp() {
    openModal("#help-modal");
}
function hideHelp() {
    closeModal("#help-modal");
}

// 代码最大长度(与后端 AnalyzeRequest.max_length 保持一致)
const MAX_CODE_CHARS = 10000;

function updateLineCount() {
    const ta = $("#code-input");
    const text = ta.value;
    const lines = text ? text.split("\n").length : 0;
    const chars = text.length;
    const overLimit = chars > MAX_CODE_CHARS;
    const nearLimit = chars > MAX_CODE_CHARS * 0.8;
    const counter = $("#line-count");
    counter.textContent = `${lines} 行 · ${chars} / ${MAX_CODE_CHARS} 字符`;
    counter.classList.toggle("count-over", overLimit);
    counter.classList.toggle("count-near", nearLimit && !overLimit);
    // 接近/超限时禁用分析按钮
    $("#analyze-btn").disabled = overLimit;
    updateLineNumbers(lines);
}

function updateLineNumbers(count) {
    const gutter = $("#line-numbers");
    // 至少显示 1 行,确保空代码时行号栏高度与 textarea 一致
    const n = Math.max(count, 1);
    let html = "";
    for (let i = 1; i <= n; i++) {
        html += `<div>${i}</div>`;
    }
    gutter.innerHTML = html;
}

// ---------- 代码语言自动检测 ----------
function detectLanguage(code) {
    // 基于关键字和语法特征的简单语言检测
    const rules = [
        { lang: "Python",   patterns: [/\bdef\s+\w+\s*\(/, /\bimport\s+\w+/, /\bfrom\s+\w+\s+import/, /\bprint\s*\(/, /\bself\b/, /\belif\b/, /\b__\w+__\b/] },
        { lang: "JavaScript", patterns: [/\bfunction\s+\w+\s*\(/, /\bvar\s+/, /\bconst\s+/, /\blet\s+/, /=>/, /console\.log/, /\bdocument\./] },
        { lang: "TypeScript", patterns: [/\binterface\s+\w+/, /:\s*(string|number|boolean)\b/, /\bPromise<"/, /\bas\s+(const|any)\b/] },
        { lang: "Java",      patterns: [/\bpublic\s+class\s+/, /\bprivate\s+\w+/, /\bvoid\s+\w+\s*\(/, /System\.out\./, /\bimport\s+java\./] },
        { lang: "C++",       patterns: [/#include\s*<.*>/, /\bstd::/, /\bcout\b/, /\bint\s+main\s*\(/, /\bnamespace\s+/] },
        { lang: "C",         patterns: [/#include\s*<.*\.h>/, /\bprintf\s*\(/, /\bint\s+main\s*\(/, /\bmalloc\s*\(/] },
        { lang: "Go",        patterns: [/\bpackage\s+main\b/, /\bfunc\s+\w+\s*\(/, /\bimport\s*\(/, /\bfmt\./] },
        { lang: "Rust",      patterns: [/\bfn\s+\w+/, /\blet\s+mut\s+/, /\bpub\s+fn/, /\buse\s+std::/] },
        { lang: "Ruby",      patterns: [/\bdef\s+\w+/, /\bend\b/, /\bputs\s/, /\brequire\s+/] },
        { lang: "PHP",       patterns: [/\?php/, /\becho\s+/, /\bfunction\s+\w+\s*\(/, /\$\w+/] },
        { lang: "SQL",       patterns: [/\bSELECT\b/i, /\bFROM\b/i, /\bWHERE\b/i, /\bCREATE\s+TABLE\b/i] },
        { lang: "Shell",     patterns: [/^#!.*bash/, /\becho\s+/, /\$\(\w+/, /\bif\s*\[/, /\bfi\b/] },
        { lang: "HTML",      patterns: [/<\/?html>/i, /<div/, /<span/, /<!DOCTYPE/i] },
        { lang: "CSS",       patterns: [/[.#]?[\w-]+\s*\{/, /\bcolor\s*:/, /\bmargin\s*:/, /\bpadding\s*:/] },
    ];
    const scores = {};
    for (const r of rules) {
        let score = 0;
        for (const p of r.patterns) {
            const matches = code.match(new RegExp(p.source, p.flags + (p.flags.includes("g") ? "" : "g")));
            if (matches) score += matches.length;
        }
        if (score > 0) scores[r.lang] = score;
    }
    // 选取得分最高的语言
    let best = null, max = 0;
    for (const [lang, score] of Object.entries(scores)) {
        if (score > max) { max = score; best = lang; }
    }
    return best;
}

// ---------- 提交分析 ----------
async function submit() {
    // 单任务约束:界面同一时刻只允许一个分析任务,重复点击不重复发请求
    if (state.currentTask) {
        setStatus("当前任务处理中,请等待完成或先点击取消", "busy");
        return;
    }
    const code = $("#code-input").value.trim();
    if (!code) {
        renderError("请先粘贴代码", { hint: "输入为空,未发起任何请求" });
        return;
    }
    if (code.length > MAX_CODE_CHARS) {
        renderError(`代码过长(${code.length} 字符,最多 ${MAX_CODE_CHARS})`, { hint: "请删减后再提交" });
        return;
    }

    // 语言自动检测
    let language = $("#language").value;
    if (language === "auto") {
        const detected = detectLanguage(code);
        if (detected) {
            language = detected;
            setStatus(`检测到语言: ${detected}`, "ok");
        } else {
            language = "Unknown";
        }
    }

    const taskId = newTaskId();
    const controller = new AbortController();
    const task = { id: taskId, controller, cancelled: false };
    state.currentTask = task;
    try {
        localStorage.setItem(RUNNING_KEY, JSON.stringify({ id: taskId, mode: state.mode, ts: Date.now() }));
    } catch {}

    const body = {
        code,
        language,
        mode: state.mode,
        task_id: taskId,
    };
    if (state.mode === "convert") {
        body.target_language = $("#target-language").value;
    }
    // 暂存本次请求,成功后写入历史记录
    state.pendingHistory = {
        id: Date.now(),
        ts: Date.now(),
        mode: state.mode,
        language,
        target_language: body.target_language || null,
        code: code.slice(0, 4000),   // 限制长度避免 localStorage 超限
    };

    setLoading(true);
    renderLoading();
    // 提交分析时若处于专注模式,自动退出以展示结果
    if ($(".workspace").classList.contains("focus-mode")) toggleFocus();
    setStatus(`正在${MODE_LABELS[state.mode]}…${language !== "auto" && language !== "Unknown" ? ` · ${language}` : ""}`, "busy");

    try {
        // 60s 超时控制:LLM 调用可能较慢,但不应无限等待
        const timeoutId = setTimeout(() => controller.abort("timeout"), 60000);
        let res;
        try {
            res = await fetch("/api/analyze", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(body),
                signal: controller.signal,
            });
        } finally {
            clearTimeout(timeoutId);
        }
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            const detail = err.detail;
            const message = typeof detail === "string"
                ? detail
                : (detail && detail.message) || `HTTP ${res.status}`;
            const e = new Error(message);
            e.code = (detail && detail.code) || err.code || "HTTP_ERROR";
            e.status = res.status;
            throw e;
        }
        const data = await res.json();
        // 迟到结果:任务已取消或已被新任务替换时直接丢弃,避免结果串台
        if (!state.currentTask || data.task_id !== task.id) {
            setStatus("已丢弃过期任务的结果", "ok");
            return;
        }
        if (data.state === "cancelled") {
            renderCancelled();
            return;
        }
        renderResult(data.result, data.elapsed_ms, data.rag_sources, data.precheck, data.warnings);
        setStatus(`完成 · ${data.elapsed_ms}ms`, "ok");
        fetchAndShowStats();
    } catch (e) {
        const aborted = e.name === "AbortError";
        if (task.cancelled) {
            renderCancelled();
            setStatus("已取消 · 仅停止界面等待,服务端可能仍在处理,迟到结果已丢弃", "ok");
        } else if (aborted) {
            const msg = "请求超时(60s),模型可能繁忙或网络不稳定";
            renderError(msg, { hint: "可点击重试;本地预检不依赖网络,仍可用于初步判断", retry: true });
            setStatus(`出错: ${msg}`, "error");
        } else {
            const msg = e.message || "请求失败";
            renderError(msg, { hint: "可重试;若反复失败,请检查模型设置或稍后再试", retry: true });
            setStatus(`出错: ${msg}`, "error");
        }
        fetchAndShowStats();   // 出错也刷新,errors 数字会增长
    } finally {
        clearRunningMarker();
        if (state.currentTask === task) state.currentTask = null;
        setLoading(false);
    }
}

/** 取消:只停止界面等待,不假装服务端已停止;迟到结果按任务编号丢弃。 */
function cancelTask() {
    const task = state.currentTask;
    if (!task) return;
    task.cancelled = true;
    // 通知后端标记取消,失败也不影响界面退出等待
    fetch(`/api/tasks/${encodeURIComponent(task.id)}/cancel`, { method: "POST" }).catch(() => {});
    try { task.controller.abort("cancelled"); } catch {}
    clearRunningMarker();
    state.currentTask = null;
    setLoading(false);
    renderCancelled();
    setStatus("已取消 · 仅停止界面等待,服务端可能仍在处理,迟到结果会被丢弃", "ok");
}

function setLoading(loading) {
    $("#analyze-btn").disabled = loading;
    $("#analyze-btn .spinner").hidden = !loading;
    $("#cancel-btn").hidden = !loading;
    // 请求进行中锁住界面切换,避免结果落到错误的模式里
    $$(".mode").forEach((b) => { b.disabled = loading; });
    $("#sample-select").disabled = loading;
}

// ---------- 渲染 ----------
function renderLoading() {
    const out = $("#output");
    out.innerHTML = `
        <div class="placeholder">
            <div class="spinner" style="width:28px;height:28px;border-width:3px;border-color:rgba(34,211,238,0.2);border-top-color:var(--accent);"></div>
            <p>${escapeHtml(MODE_META[state.mode].pending)}</p>
        </div>`;
}

function renderPlaceholder() {
    const meta = MODE_META[state.mode];
    const out = $("#output");
    out.innerHTML = `
        <div class="placeholder">
            <div class="placeholder-icon">${meta.icon}</div>
            <p>${escapeHtml(meta.placeholder)}</p>
            <small>${escapeHtml(meta.tip)}</small>
        </div>`;
    $("#result-meta").textContent = "";
    state.lastMarkdown = "";
    $("#copy-btn").hidden = true;
    $("#download-btn").hidden = true;
    $("#search-box").hidden = true;
    $("#search-input").value = "";
    clearSearchHighlights();
}

// 只负责把结果画到右侧面板,并按模式缓存(不写历史记录)
function paintResult(markdown, elapsedMs, ragSources, precheck) {
    const out = $("#output");
    const html = renderMarkdown(markdown);
    // 本地离线预检摘要:展示耗时与命中数,说明 AI 之前已完成初步处理
    let badge = "";
    if (precheck) {
        badge = `<div class="precheck-badge">⚡ 本地预检 ${precheck.ms}ms · ${precheck.lines} 行 · `
            + `${precheck.definitions} 个定义 · ${precheck.risks} 处规则命中</div>`;
    }
    out.innerHTML = badge + html;
    // RAG 来源提示
    if (ragSources && ragSources.length > 0) {
        const ragHtml = `
            <div class="rag-footer">
                <span class="rag-badge">📚 基于 ${ragSources.length} 条知识库片段</span>
                <div class="rag-sources">
                    ${ragSources.map((s, i) => `
                        <button type="button" class="rag-source-tag" data-rag-index="${i}"
                                title="相关度 ${(s.score * 100).toFixed(0)}% · 点击查看片段原文">
                            ${escapeHtml(s.source)}·#${s.chunk_id}
                        </button>
                    `).join("")}
                </div>
            </div>`;
        out.insertAdjacentHTML("beforeend", ragHtml);
    }
    $("#result-meta").textContent = `${elapsedMs}ms`;
    out.scrollTop = 0;
    // 保存结果并显示复制/导出按钮
    state.lastMarkdown = markdown;
    state.lastMeta = { elapsedMs, ragSources, precheck };
    state.resultByMode[state.mode] = { markdown, elapsedMs, ragSources, precheck };
    $("#copy-btn").hidden = false;
    $("#download-btn").hidden = false;
    $("#search-box").hidden = false;
    // 若搜索框有关键词,重新应用高亮
    const sq = $("#search-input").value.trim();
    if (sq) doSearch(sq);
}

// 点击来源标签:展示对应知识库片段原文
function showRagSnippet(index) {
    const cached = state.resultByMode[state.mode];
    const src = cached && cached.ragSources ? cached.ragSources[index] : null;
    if (src) showSnippet(src);
}

/** 通用片段详情弹窗:结果区标签与知识库检索结果共用。 */
function showSnippet(src) {
    if (!src) return;
    state.lastSnippet = src.content || "";
    $("#rag-title").textContent = `${src.source} · 片段 #${src.chunk_id}`;
    const score = typeof src.score === "number" ? (src.score * 100).toFixed(0) + "%" : "—";
    $("#rag-meta").textContent = `相关度 ${score}${src.section ? " · 章节 " + src.section : ""}`;
    $("#rag-content").innerHTML = renderMarkdown(
        src.content || "该片段没有可显示的正文(请重新分析后再试)"
    );
    $("#rag-content").scrollTop = 0;
    openModal("#rag-modal");
}

function verifyBannerHtml() {
    return `
        <div class="verify-banner">
            <strong>需人工核验</strong>:AI 结果可能存在遗漏或误判,请核对后再使用。
            <div class="verify-actions">
                <button type="button" data-verify-action="regen">重新生成</button>
                <button type="button" data-verify-action="edit">编辑结果</button>
                <button type="button" data-verify-action="manual">转为人工处理</button>
                <button type="button" data-verify-action="discard">放弃结果</button>
            </div>
        </div>`;
}

function warningsHtml(warnings) {
    const items = warnings.map((w) => `<li>${escapeHtml(w.message || w.code || "输出校验未通过")}</li>`).join("");
    const codes = warnings.map((w) => w.code || "");
    const title = codes.includes("OUTPUT_LEAK") ? "结果未通过安全校验"
        : codes.includes("OUTPUT_STRUCTURE") ? "结果可能不完整" : "安全提示";
    return `<div class="warn-banner"><strong>${title}</strong><ul>${items}</ul></div>`;
}

function renderResult(markdown, elapsedMs, ragSources, precheck, warnings) {
    paintResult(markdown, elapsedMs, ragSources, precheck);
    const out = $("#output");
    // 试用反馈:核验提示前置到结果顶部,避免用户滚动到底部才看到
    out.insertAdjacentHTML("afterbegin", verifyBannerHtml());
    if (Array.isArray(warnings) && warnings.length) {
        out.insertAdjacentHTML("afterbegin", warningsHtml(warnings));
    }
    // 写入历史记录(仅分析成功且通过安全/结构校验时,避免把不可信结果沉淀下来)
    if (state.pendingHistory) {
        const codes = (warnings || []).map((w) => w.code);
        const blocked = codes.includes("OUTPUT_STRUCTURE") || codes.includes("OUTPUT_LEAK");
        if (!blocked) {
            addHistory({ ...state.pendingHistory, result: markdown, elapsed_ms: elapsedMs });
        }
        state.pendingHistory = null;
    }
}

function renderError(msg, opts = {}) {
    const out = $("#output");
    const hint = opts.hint ? `<p class="error-hint">${escapeHtml(opts.hint)}</p>` : "";
    const retry = opts.retry
        ? `<div class="verify-actions"><button type="button" id="retry-btn">重试</button></div>` : "";
    out.innerHTML = `<div class="error-box">⚠️ ${escapeHtml(msg)}${hint}${retry}</div>`;
    const btn = $("#retry-btn");
    if (btn) btn.addEventListener("click", submit);
    // 错误状态下隐藏复制/导出按钮
    state.lastMarkdown = "";
    delete state.resultByMode[state.mode];
    state.pendingHistory = null;   // 失败请求不入库
    $("#copy-btn").hidden = true;
    $("#download-btn").hidden = true;
    $("#search-box").hidden = true;
    clearSearchHighlights();
}

function renderCancelled() {
    const out = $("#output");
    out.innerHTML = `
        <div class="placeholder">
            <div class="placeholder-icon">×</div>
            <p>已取消本次分析</p>
            <small>仅停止界面等待,服务端调用可能仍在继续,迟到结果不会显示</small>
            <div class="verify-actions"><button type="button" id="retry-btn">重新分析</button></div>
        </div>`;
    const btn = $("#retry-btn");
    if (btn) btn.addEventListener("click", submit);
    state.lastMarkdown = "";
    delete state.resultByMode[state.mode];
    state.pendingHistory = null;
    $("#copy-btn").hidden = true;
    $("#download-btn").hidden = true;
    $("#search-box").hidden = true;
    clearSearchHighlights();
}

/** 结果区的人工接力动作:重新生成 / 编辑 / 转人工 / 放弃。 */
function handleVerifyAction(action) {
    if (action === "regen") {
        submit();
        return;
    }
    if (action === "edit") {
        startEditResult();
        return;
    }
    if (action === "manual") {
        toManual();
        return;
    }
    if (action === "discard") {
        discardResult();
    }
}

function startEditResult() {
    if (!state.lastMarkdown) return;
    const out = $("#output");
    out.innerHTML = `
        <textarea class="edit-area" id="edit-area" spellcheck="false">${escapeHtml(state.lastMarkdown)}</textarea>
        <div class="edit-actions">
            <button type="button" class="btn-primary" id="edit-save">保存修改</button>
            <button type="button" class="btn-secondary" id="edit-cancel">放弃修改</button>
        </div>`;
    $("#edit-save").addEventListener("click", () => {
        const text = $("#edit-area").value.trim();
        if (!text) {
            setStatus("结果不能为空,可直接放弃本次结果", "error");
            return;
        }
        state.lastMarkdown = text;
        const meta = state.lastMeta || {};
        paintResult(text, meta.elapsedMs || 0, meta.ragSources, meta.precheck);
        state.resultByMode[state.mode] = {
            markdown: text, elapsedMs: meta.elapsedMs || 0,
            ragSources: meta.ragSources, precheck: meta.precheck,
        };
        $("#output").insertAdjacentHTML("afterbegin", verifyBannerHtml());
        setStatus("已保存人工修改", "ok");
    });
    $("#edit-cancel").addEventListener("click", () => {
        const cached = state.resultByMode[state.mode];
        if (cached) {
            paintResult(cached.markdown, cached.elapsedMs, cached.ragSources, cached.precheck);
            $("#output").insertAdjacentHTML("afterbegin", verifyBannerHtml());
        } else {
            renderPlaceholder();
        }
        setStatus("已放弃修改", "ok");
    });
    setStatus("正在编辑结果,保存后复制与导出将使用修改后的内容", "busy");
}

function toManual() {
    const markdown = state.lastMarkdown;
    if (!markdown) return;
    $("#output").innerHTML = `
        <div class="manual-box">
            <h4>已转为人工处理</h4>
            <ol>
                <li>核对 AI 指出的位置是否真实存在,标记误报。</li>
                <li>逐条确认成因,必要时在本地复现。</li>
                <li>按项目规范修改代码,并补充对应测试。</li>
                <li>重新运行验证,记录处理结论。</li>
            </ol>
            <details>
                <summary>查看 AI 原始结果(仅供参考)</summary>
                ${renderMarkdown(markdown)}
            </details>
        </div>`;
    $("#copy-btn").hidden = true;
    $("#download-btn").hidden = true;
    $("#search-box").hidden = true;
    setStatus("已转人工处理 · AI 结果仅作参考", "ok");
}

function discardResult() {
    state.lastMarkdown = "";
    delete state.resultByMode[state.mode];
    renderPlaceholder();
    setStatus("已放弃本次 AI 结果", "ok");
}

function setStatus(text, level) {
    $("#status").textContent = text;
    const dot = $("#status-dot");
    dot.classList.remove("busy", "error");
    if (level === "busy") dot.classList.add("busy");
    if (level === "error") dot.classList.add("error");
}

// 会话统计显示(非关键路径,静默失败)
async function fetchAndShowStats() {
    try {
        const res = await fetch("/api/stats");
        if (!res.ok) return;
        renderStats(await res.json());
    } catch {}
}

function renderStats(s) {
    const parts = [`会话 ${s.total ?? 0} 次`];
    if (s.min_ms != null) parts.push(`最快 ${s.min_ms}ms`);
    if (s.avg_ms) parts.push(`平均 ${s.avg_ms}ms`);
    if (s.errors) parts.push(`⚠ ${s.errors}`);
    $("#session-stats").textContent = parts.join(" · ");
}

// ---------- 剪贴板写入(Clipboard API + 降级方案) ----------
async function copyText(text) {
    try {
        await navigator.clipboard.writeText(text);
        return true;
    } catch {
        // 降级:临时 textarea 兼容不支持 Clipboard API 的浏览器/非安全上下文
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.left = "-9999px";
        document.body.appendChild(ta);
        ta.select();
        let ok = false;
        try { ok = document.execCommand("copy"); } catch { ok = false; }
        document.body.removeChild(ta);
        return ok;
    }
}

// ---------- 代码块单独复制 ----------
async function copyCodeBlock(btn) {
    const code = btn.parentElement.querySelector("code");
    if (!code) return;
    if (!(await copyText(code.textContent))) {
        setStatus("复制失败,请手动选择复制", "error");
        return;
    }
    btn.classList.add("copied");
    btn.textContent = "✓";
    clearTimeout(btn._copyTimer);
    btn._copyTimer = setTimeout(() => {
        btn.classList.remove("copied");
        btn.textContent = "⎘";
    }, 1500);
}

// ---------- 复制结果 ----------
async function copyResult() {
    if (!state.lastMarkdown) return;
    const btn = $("#copy-btn");
    const label = $(".copy-label");
    if (!(await copyText(state.lastMarkdown))) {
        setStatus("复制失败,请手动选择复制", "error");
        return;
    }
    label.textContent = "已复制";
    btn.classList.add("copied");
    setStatus("结果已复制到剪贴板", "ok");
    // 2秒后恢复按钮文案
    clearTimeout(state._copyTimer);
    state._copyTimer = setTimeout(() => {
        label.textContent = "复制结果";
        btn.classList.remove("copied");
    }, 2000);
}

// ---------- 导出结果为 Markdown 文件 ----------
function downloadResult() {
    if (!state.lastMarkdown) return;
    const blob = new Blob([state.lastMarkdown], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const ts = new Date();
    const stamp = `${ts.getFullYear()}${String(ts.getMonth() + 1).padStart(2, "0")}${String(ts.getDate()).padStart(2, "0")}-${String(ts.getHours()).padStart(2, "0")}${String(ts.getMinutes()).padStart(2, "0")}${String(ts.getSeconds()).padStart(2, "0")}`;
    const a = document.createElement("a");
    a.href = url;
    a.download = `${MODE_LABELS[state.mode]}-${stamp}.md`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    setStatus("结果已导出为 Markdown 文件", "ok");
}

// ---------- 清空代码与结果 ----------
function clearAll() {
    if (state.currentTask) {
        setStatus("任务处理中,请先点击取消或等待完成后再清空", "busy");
        return;
    }
    const hasContent = $("#code-input").value.trim() || $("#output").innerHTML.trim();
    if (hasContent && !confirm("确定清空代码和结果吗?")) return;
    $("#code-input").value = "";
    $("#sample-select").value = "";
    clearDraft();
    state.savedDraftCode = "";   // 清空后与空同步,避免关闭时误弹提示
    updateLineCount();
    // 清空各界面缓存,并把结果区还原为当前界面的占位提示
    state.resultByMode = {};
    state.lastMeta = null;
    renderPlaceholder();
    setStatus("已清空", "ok");
    $("#code-input").focus();
}

// ---------- 启动 ----------
init();

