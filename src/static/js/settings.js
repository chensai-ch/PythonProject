// 模型设置弹窗:本地 Ollama / 在线 OpenAI 兼容接口的统一配置入口
// 依赖 app.js 的 $(...)、openModal/closeModal、setStatus;脚本在其之前加载,函数调用时才解析。

let _llmData = null;          // /api/llm/settings 的最近一次响应
let _llmPresetMap = {};       // provider id -> preset

function openLlmModal() {
    openModal("#llm-modal");
    loadLlmSettings();
}

async function loadLlmSettings() {
    $("#llm-status").textContent = "加载中...";
    $("#llm-status").className = "settings-status";
    try {
        const res = await fetch("/api/llm/settings");
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        _llmData = data;
        _llmPresetMap = {};
        (data.presets || []).forEach((p) => { _llmPresetMap[p.id] = p; });
        renderLlmProviders(data.presets || [], data.settings.provider);
        applyLlmForm(data.settings);
        renderLlmStatus();
    } catch (e) {
        $("#llm-status").textContent = `加载失败:${e.message}`;
        $("#llm-status").className = "settings-status settings-err";
    }
}

function renderLlmProviders(presets, selected) {
    const sel = $("#llm-provider");
    sel.innerHTML = presets
        .map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.label)}</option>`)
        .join("");
    if (selected) sel.value = selected;
}

function applyLlmForm(s) {
    $("#llm-base").value = s.api_base || "";
    $("#llm-model").value = s.model || "";
    $("#llm-timeout").value = s.timeout || 120;
    // 密钥不回填明文:已有 Key 时提示留空保持
    const keyInput = $("#llm-key");
    keyInput.value = "";
    keyInput.placeholder = s.has_key
        ? `已配置 ${s.api_key_masked}(留空保持不变)`
        : "本地模型可留空";
    renderLlmHint(s.provider);
    $("#llm-key-state").textContent = s.has_key
        ? `当前 Key:${s.api_key_masked},保存时留空则保持不变`
        : "尚未配置 API Key";
}

function renderLlmHint(provider) {
    const preset = _llmPresetMap[provider];
    $("#llm-hint").textContent = preset ? preset.hint : "";
}

function renderLlmStatus() {
    if (!_llmData) return;
    const s = _llmData.settings;
    const preset = _llmPresetMap[s.provider];
    const label = preset ? preset.label : s.provider;
    const state = _llmData.available ? "可用" : "未就绪 · 将使用 Mock 回答";
    $("#llm-status").textContent = `当前:${label} · ${s.model} · ${state}`;
    $("#llm-status").className = "settings-status " + (_llmData.available ? "settings-ok" : "settings-warn");
}

// 切换接入方式:自动填入该预设的地址/模型,避免用户手抄
function onLlmProviderChange() {
    const provider = $("#llm-provider").value;
    const preset = _llmPresetMap[provider];
    if (!preset) return;
    if (preset.api_base) $("#llm-base").value = preset.api_base;
    if (preset.model) $("#llm-model").value = preset.model;
    renderLlmHint(provider);
}

/** 收集表单;api_key 仅在用户输入了新值时提交(留空表示保持不变)。 */
function collectLlmPayload() {
    const payload = {
        provider: $("#llm-provider").value,
        api_base: $("#llm-base").value.trim(),
        model: $("#llm-model").value.trim(),
        timeout: parseInt($("#llm-timeout").value, 10) || 120,
    };
    const key = $("#llm-key").value.trim();
    if (key) payload.api_key = key;
    return payload;
}

async function saveLlmSettings() {
    const btn = $("#llm-save-btn");
    btn.disabled = true;
    btn.textContent = "保存中...";
    try {
        const res = await fetch("/api/llm/settings", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(collectLlmPayload()),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        _llmData = {
            ...(_llmData || {}),
            settings: data.settings,
            available: data.available,
        };
        applyLlmForm(data.settings);
        renderLlmStatus();
        setStatus("模型设置已保存", "ok");
    } catch (e) {
        $("#llm-status").textContent = `保存失败:${e.message}`;
        $("#llm-status").className = "settings-status settings-err";
    } finally {
        btn.disabled = false;
        btn.textContent = "保存设置";
    }
}

async function testLlmConnection() {
    const btn = $("#llm-test-btn");
    btn.disabled = true;
    btn.textContent = "测试中...";
    $("#llm-status").textContent = "正在连接模型服务...";
    $("#llm-status").className = "settings-status";
    try {
        const res = await fetch("/api/llm/test", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(collectLlmPayload()),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        if (data.ok) {
            $("#llm-status").textContent =
                `连接成功 · ${data.model} · ${data.latency_ms}ms · 回复:${data.preview || "(空)"}`;
            $("#llm-status").className = "settings-status settings-ok";
            setStatus("模型连接测试通过", "ok");
        } else {
            $("#llm-status").textContent = `连接失败:${data.error || "未知错误"}`;
            $("#llm-status").className = "settings-status settings-err";
            setStatus("模型连接测试失败", "err");
        }
    } catch (e) {
        $("#llm-status").textContent = `测试失败:${e.message}`;
        $("#llm-status").className = "settings-status settings-err";
    } finally {
        btn.disabled = false;
        btn.textContent = "测试连接";
    }
}

function bindLlmSettingsEvents() {
    $("#llm-provider").addEventListener("change", onLlmProviderChange);
    $("#llm-save-btn").addEventListener("click", saveLlmSettings);
    $("#llm-test-btn").addEventListener("click", testLlmConnection);
    // Ctrl+Enter 快速保存
    $("#llm-modal").addEventListener("keydown", (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key === "Enter") saveLlmSettings();
    });
}
