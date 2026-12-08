// TextTools - 文本工具合集(项目网页版入口)
// 所有处理均在浏览器本地完成，不发起任何网络请求。

// ---------- 访问令牌(可选) ----------
// 服务端设置 API_AUTH_TOKEN 后，用 /?token=xxx 打开页面；
// 令牌存入 sessionStorage(与 AI 编程助手页面共用)，跳转后无需重复携带。
(function readAuthToken() {
    try {
        const params = new URLSearchParams(location.search);
        const token = params.get("token");
        if (!token) return;
        sessionStorage.setItem("api_token", token);
        params.delete("token");
        const qs = params.toString();
        history.replaceState(null, "", location.pathname + (qs ? "?" + qs : "") + location.hash);
    } catch (e) {
        // sessionStorage 不可用时忽略
    }
})();

// 仅在 FastAPI 后端可用时显示「AI 编程助手」入口；
// 纯静态部署没有后端，隐藏入口避免跳到 404。
(function setupAssistantLink() {
    const link = document.getElementById('assistant-link');
    if (!link) return;
    fetch('/health', { cache: 'no-store' })
        .then(r => (r.ok ? r.json() : null))
        .then(data => {
            if (data && data.status === 'ok') link.hidden = false;
        })
        .catch(() => {});
})();

// Tab 切换
document.querySelectorAll('.tab-btn').forEach(btn => {
    btn.addEventListener('click', () => {
        document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
        document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
        btn.classList.add('active');
        document.getElementById(btn.dataset.tab).classList.add('active');
    });
});

// 字数统计
const wcInput = document.getElementById('wc-input');
wcInput.addEventListener('input', updateWordCount);

function updateWordCount() {
    const text = wcInput.value;
    document.getElementById('wc-chars').textContent = text.length;
    document.getElementById('wc-chars-no-space').textContent = text.replace(/\s/g, '').length;
    document.getElementById('wc-words').textContent = text.trim() ? text.trim().split(/\s+/).length : 0;
    document.getElementById('wc-cn').textContent = (text.match(/[\u4e00-\u9fa5]/g) || []).length;
    document.getElementById('wc-lines').textContent = text ? text.split('\n').length : 0;
    document.getElementById('wc-paragraphs').textContent = text.trim() ? text.trim().split(/\n\s*\n/).length : 0;
}

// 大小写转换
function getCCInput() {
    return document.getElementById('cc-input').value;
}
function setCCOutput(val) {
    document.getElementById('cc-output').value = val;
}

function toUpperCaseText() { setCCOutput(getCCInput().toUpperCase()); }
function toLowerCaseText() { setCCOutput(getCCInput().toLowerCase()); }
function toTitleCase() {
    setCCOutput(getCCInput().replace(/\w\S*/g, t => t.charAt(0).toUpperCase() + t.substr(1).toLowerCase()));
}
function toSentenceCase() {
    setCCOutput(getCCInput().toLowerCase().replace(/(^\s*\w|[.!?]\s*\w)/g, c => c.toUpperCase()));
}
function toggleCase() {
    setCCOutput(getCCInput().split('').map(c => c === c.toUpperCase() ? c.toLowerCase() : c.toUpperCase()).join(''));
}

// JSON 处理
function getJFInput() { return document.getElementById('jf-input').value; }
function setJFOutput(val) { document.getElementById('jf-output').value = val; }
function setJFStatus(msg, type) {
    const el = document.getElementById('jf-status');
    el.textContent = msg;
    el.className = 'status ' + (type || '');
}

function formatJson() {
    try {
        const parsed = JSON.parse(getJFInput());
        setJFOutput(JSON.stringify(parsed, null, 2));
        setJFStatus('✓ JSON 格式化成功', 'success');
    } catch (e) {
        setJFStatus('✗ 解析失败: ' + e.message, 'error');
    }
}

function minifyJson() {
    try {
        const parsed = JSON.parse(getJFInput());
        setJFOutput(JSON.stringify(parsed));
        setJFStatus('✓ JSON 压缩成功', 'success');
    } catch (e) {
        setJFStatus('✗ 解析失败: ' + e.message, 'error');
    }
}

function validateJson() {
    try {
        JSON.parse(getJFInput());
        setJFStatus('✓ 有效的 JSON', 'success');
    } catch (e) {
        setJFStatus('✗ 无效的 JSON: ' + e.message, 'error');
    }
}

// URL 编码
function encodeUrl() {
    document.getElementById('url-output').value = encodeURIComponent(document.getElementById('url-input').value);
}
function decodeUrl() {
    try {
        document.getElementById('url-output').value = decodeURIComponent(document.getElementById('url-input').value);
    } catch (e) {
        document.getElementById('url-output').value = '解码失败: ' + e.message;
    }
}

// Base64
function encodeB64() {
    try {
        const text = document.getElementById('b64-input').value;
        document.getElementById('b64-output').value = btoa(unescape(encodeURIComponent(text)));
        document.getElementById('b64-status').textContent = '';
    } catch (e) {
        document.getElementById('b64-status').textContent = '编码失败';
    }
}
function decodeB64() {
    try {
        const text = document.getElementById('b64-input').value;
        document.getElementById('b64-output').value = decodeURIComponent(escape(atob(text)));
        document.getElementById('b64-status').textContent = '';
    } catch (e) {
        document.getElementById('b64-status').textContent = '无效的 Base64 字符串';
    }
}

// 文本清洗
function getTCInput() { return document.getElementById('tc-input').value; }
function setTCOutput(val) { document.getElementById('tc-output').value = val; }

function removeExtraSpaces() { setTCOutput(getTCInput().replace(/[ \t]+/g, ' ')); }
function removeEmptyLines() { setTCOutput(getTCInput().replace(/^\s*\n/gm, '').replace(/\n\s*\n/g, '\n')); }
function removeLineNumbers() { setTCOutput(getTCInput().replace(/^\s*\d+[\.\):]\s*/gm, '')); }
function trimLines() { setTCOutput(getTCInput().split('\n').map(l => l.trim()).join('\n')); }
function dedupeLines() {
    const lines = getTCInput().split('\n');
    setTCOutput([...new Set(lines)].join('\n'));
}
function sortLines() {
    setTCOutput(getTCInput().split('\n').sort().join('\n'));
}

// 复制功能
function copyOutput(id) {
    const el = document.getElementById(id);
    if (!el.value) return;
    el.select();
    document.execCommand('copy');
    const orig = el.value;
    el.value = '✓ 已复制到剪贴板\n\n' + orig;
    setTimeout(() => { el.value = orig; }, 800);
}

// 按钮事件绑定(集中绑定，避免内联 onclick，以符合 CSP script-src 'self')
const ACTIONS = {
    'upper': toUpperCaseText,
    'lower': toLowerCaseText,
    'title': toTitleCase,
    'sentence': toSentenceCase,
    'toggle': toggleCase,
    'format-json': formatJson,
    'minify-json': minifyJson,
    'validate-json': validateJson,
    'encode-url': encodeUrl,
    'decode-url': decodeUrl,
    'encode-b64': encodeB64,
    'decode-b64': decodeB64,
    'remove-extra-spaces': removeExtraSpaces,
    'remove-empty-lines': removeEmptyLines,
    'remove-line-numbers': removeLineNumbers,
    'trim-lines': trimLines,
    'dedupe-lines': dedupeLines,
    'sort-lines': sortLines
};

document.querySelectorAll('[data-action]').forEach(btn => {
    const fn = ACTIONS[btn.dataset.action];
    if (fn) btn.addEventListener('click', fn);
});

document.querySelectorAll('[data-copy]').forEach(btn => {
    btn.addEventListener('click', () => copyOutput(btn.dataset.copy));
});

// 初始化字数统计
updateWordCount();
