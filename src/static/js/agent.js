// Agent 面板:目标输入、SSE 流式运行、工具清单与历史运行回看
// 依赖 app.js 提供的 $(...)、escapeHtml、openModal/closeModal;
// 页面按 markdown.js → agent.js → app.js 顺序加载,函数在调用时才解析。

const AGENT_GOAL_KEY = "code_assistant_agent_goal";

// 状态 → 文案/配色,历史列表与本次运行共用
const AGENT_STATUS = {
    completed: { label: "✓ 完成", cls: "agent-ok" },
    steps_exceeded: { label: "⚠ 步数上限", cls: "agent-warn" },
    timeout: { label: "⚠ 超时", cls: "agent-warn" },
    stop: { label: "⏹ 已停止", cls: "agent-warn" },
    error: { label: "✗ 异常", cls: "agent-err" },
    running: { label: "… 运行中", cls: "" },
};

let _agentEventSource = null;
let _agentToolsCache = null;

/** 绑定 Agent 面板内部控件(弹窗开合由 app.js 的 bindModal 统一处理)。 */
function bindAgentEvents() {
    $("#agent-run-btn").addEventListener("click", runAgent);
    $("#agent-goal").addEventListener("keydown", (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key === "Enter") runAgent();
    });
    // 快捷目标:一键填入,省去手动输入
    $("#agent-quick").addEventListener("click", (e) => {
        const chip = e.target.closest(".agent-chip");
        if (!chip) return;
        $("#agent-goal").value = chip.dataset.goal || "";
        $("#agent-goal").focus();
    });
    $("#agent-history-btn").addEventListener("click", toggleAgentHistory);
    $("#agent-tools-btn").addEventListener("click", toggleAgentTools);
}

function openAgentModal() {
    openModal("#agent-modal");
    $("#agent-steps").innerHTML = '<p class="kb-empty">运行后将在此显示 Agent 步数与工具调用链</p>';
    $("#agent-answer").hidden = true;
    $("#agent-history").hidden = true;
    $("#agent-history-btn").classList.remove("active");
    $("#agent-tools").hidden = true;
    $("#agent-tools-btn").classList.remove("active");
    $("#agent-meta").textContent = "就绪";
    $("#agent-meta").className = "agent-meta";
    // 恢复上次使用的目标,免去重复输入
    if (!$("#agent-goal").value.trim()) {
        try {
            const saved = localStorage.getItem(AGENT_GOAL_KEY);
            if (saved) $("#agent-goal").value = saved;
        } catch {}
    }
}

function closeAgentModal() {
    // 运行中断开 SSE:服务端 generator 的 finally 会发出停止信号,
    // 循环在下一步前退出,不会在后台空跑到总时限。
    if (_agentEventSource) {
        _agentEventSource.close();
        _agentEventSource = null;
        $("#agent-meta").textContent = "已断开 · 运行已请求停止";
        $("#agent-meta").className = "agent-meta agent-warn";
        $("#agent-run-btn").disabled = false;
        $("#agent-spinner").hidden = true;
    }
    closeModal("#agent-modal");
}

// ---------- 可用工具列表 ----------

async function toggleAgentTools() {
    const box = $("#agent-tools");
    const btn = $("#agent-tools-btn");
    if (!box.hidden) {
        box.hidden = true;
        btn.classList.remove("active");
        return;
    }
    // 与「最近运行」互斥,避免两块列表同时占满面板
    $("#agent-history").hidden = true;
    $("#agent-history-btn").classList.remove("active");
    box.hidden = false;
    btn.classList.add("active");
    if (_agentToolsCache) {
        renderAgentTools(_agentToolsCache);
        return;
    }
    box.innerHTML = '<p class="kb-empty">加载中...</p>';
    try {
        const res = await fetch("/api/agent/tools");
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const tools = await res.json();
        if (!Array.isArray(tools)) throw new Error("返回格式异常");
        _agentToolsCache = tools;
        renderAgentTools(tools);
    } catch (e) {
        box.innerHTML = `<p class="kb-empty">加载失败:${escapeHtml(e.message)}</p>`;
    }
}

function renderAgentTools(tools) {
    const box = $("#agent-tools");
    if (!tools.length) {
        box.innerHTML = '<p class="kb-empty">没有已注册的工具</p>';
        return;
    }
    box.innerHTML = tools.map((t) => {
        const params = Array.isArray(t.params) ? t.params : [];
        const paramsHtml = params.length
            ? params.map((p) => {
                const limits = [];
                if (p.type === "int" || p.type === "float") {
                    if (p.min_val !== null && p.min_val !== undefined) limits.push(`≥${p.min_val}`);
                    if (p.max_val !== null && p.max_val !== undefined) limits.push(`≤${p.max_val}`);
                } else {
                    if (p.min_len) limits.push(`≥${p.min_len}字`);
                    if (p.max_len) limits.push(`≤${p.max_len}字`);
                }
                const flags = `${p.required ? "必填" : "可选"}${limits.length ? " · " + limits.join(" ") : ""}`;
                return `<span class="agent-tool-param"><b>${escapeHtml(String(p.name))}</b> ${escapeHtml(String(p.type || "any"))} <i>${escapeHtml(flags)}</i></span>`;
            }).join("")
            : '<span class="agent-tool-param">无参数</span>';
        const badges = [
            t.read_only
                ? '<span class="agent-badge agent-badge-safe">只读</span>'
                : '<span class="agent-badge agent-badge-warn">可写</span>',
            t.needs_confirmation ? '<span class="agent-badge agent-badge-warn">需确认</span>' : "",
            `<span class="agent-badge">超时 ${escapeHtml(String(t.timeout_s ?? "-"))}s</span>`,
        ].join("");
        return `
        <div class="agent-tool">
            <div class="agent-tool-head">
                <span class="agent-tool-name">${escapeHtml(String(t.name))}</span>
                ${badges}
            </div>
            <div class="agent-tool-desc">${escapeHtml(String(t.description || ""))}</div>
            <div class="agent-tool-params">${paramsHtml}</div>
        </div>`;
    }).join("");
}

// ---------- 最近运行记录 ----------

async function toggleAgentHistory() {
    const box = $("#agent-history");
    if (!box.hidden) {
        box.hidden = true;
        $("#agent-history-btn").classList.remove("active");
        return;
    }
    box.hidden = false;
    $("#agent-history-btn").classList.add("active");
    // 与「可用工具」互斥
    $("#agent-tools").hidden = true;
    $("#agent-tools-btn").classList.remove("active");
    await loadAgentHistory();
}

async function loadAgentHistory() {
    const box = $("#agent-history");
    box.innerHTML = '<p class="kb-empty">加载中...</p>';
    try {
        const res = await fetch("/api/agent/logs?limit=10");
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const logs = await res.json();
        if (!Array.isArray(logs) || logs.length === 0) {
            box.innerHTML = '<p class="kb-empty">暂无运行记录</p>';
            return;
        }
        // 后端按「旧 → 新」返回,列表展示最新的在前
        box.innerHTML = logs.slice().reverse().map((log) => {
            const st = AGENT_STATUS[log.status] || { label: log.status, cls: "" };
            const tools = Array.isArray(log.tools) ? log.tools : [];
            const toolsText = tools.length
                ? `工具: ${tools.map((t) => escapeHtml(String(t))).join(" · ")}`
                : "未调用工具";
            return `
            <div class="agent-history-item" data-run-id="${escapeHtml(String(log.run_id))}" title="点击查看该次运行详情">
                <div class="agent-history-head">
                    <span class="agent-history-status ${st.cls}">${escapeHtml(st.label)}</span>
                    <span class="agent-history-goal">${escapeHtml(String(log.goal || "(空目标)"))}</span>
                    <span class="agent-history-time">${escapeHtml(String(log.steps ?? 0))} 步 · ${escapeHtml(String(log.total_time_s ?? 0))}s</span>
                </div>
                <div class="agent-history-tools">${escapeHtml(toolsText)}</div>
            </div>`;
        }).join("");
        box.querySelectorAll(".agent-history-item").forEach((el) => {
            el.addEventListener("click", () => loadAgentRunDetail(el.dataset.runId, el));
        });
    } catch (e) {
        box.innerHTML = `<p class="kb-empty">加载失败:${escapeHtml(e.message)}</p>`;
    }
}

async function loadAgentRunDetail(runId, itemEl) {
    const box = $("#agent-history");
    box.querySelectorAll(".agent-history-item").forEach((el) => {
        el.classList.toggle("active", el === itemEl);
    });
    $("#agent-steps").innerHTML = '<p class="kb-empty">加载运行详情...</p>';
    $("#agent-answer").hidden = true;
    try {
        const res = await fetch(`/api/agent/logs/${encodeURIComponent(runId)}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const log = await res.json();
        $("#agent-steps").innerHTML = "";
        (log.steps || []).forEach(renderAgentStep);
        if (!$("#agent-steps").children.length) {
            $("#agent-steps").innerHTML = '<p class="kb-empty">该次运行没有步骤记录</p>';
        }
        renderAgentStatus(log);
        // 标注这是历史回看,避免与当前运行状态混淆
        $("#agent-meta").textContent = "[历史] " + $("#agent-meta").textContent;
    } catch (e) {
        $("#agent-steps").innerHTML = `<p class="kb-empty">加载失败:${escapeHtml(e.message)}</p>`;
    }
}

function renderAgentStep(step) {
    const stepsDiv = $("#agent-steps");
    // 如果开头有 placeholder 就清掉
    if (stepsDiv.querySelector(".kb-empty")) stepsDiv.innerHTML = "";

    let cls = "";
    const parts = [];
    if (step.action === "tool_call") {
        const tr = step.tool_result || {};
        const trStatus = tr.status || "";
        cls = trStatus === "ok" ? "agent-step-ok" :
              trStatus === "param_error" || trStatus === "not_found" ? "agent-step-warn" :
              trStatus === "timeout" || trStatus === "error" || trStatus === "rejected" ? "agent-step-err" : "";
        parts.push(`<div class="agent-step ${cls}">`);
        parts.push(`<span class="agent-step-num">#${step.step_index + 1}</span>`);
        parts.push(`<span class="agent-step-action">call</span>`);
        parts.push(`<span class="agent-step-name">${escapeHtml(step.tool_name || "?")}</span>`);
        const paramsStr = JSON.stringify(step.tool_params || {});
        if (paramsStr && paramsStr !== "{}") {
            parts.push(`<span class="agent-step-params">${escapeHtml(paramsStr)}</span>`);
        }
        const resultStr = tr.result ? JSON.stringify(tr.result).slice(0, 80) : (tr.message || "");
        if (resultStr) {
            parts.push(`<span class="agent-step-result">→ ${escapeHtml(resultStr)}</span>`);
        }
        if (tr.latency_ms) parts.push(`<span class="agent-step-time">${tr.latency_ms}ms</span>`);
        if (tr.model_latency_ms) parts.push(`<span class="agent-step-time">model ${tr.model_latency_ms}ms</span>`);
        parts.push(`</div>`);
    } else if (step.action === "final") {
        parts.push(`<div class="agent-step agent-step-final">`);
        parts.push(`<span class="agent-step-num">#${step.step_index + 1}</span>`);
        parts.push(`<span class="agent-step-action">final</span>`);
        parts.push(`</div>`);
    } else {
        cls = "agent-step-err";
        parts.push(`<div class="agent-step ${cls}">`);
        parts.push(`<span class="agent-step-num">#${step.step_index + 1}</span>`);
        parts.push(`<span class="agent-step-action">${escapeHtml(step.action)}</span>`);
        if (step.error) parts.push(`<span class="agent-step-error">${escapeHtml(step.error)}</span>`);
        parts.push(`</div>`);
    }

    // 实时追加,scroll 到底
    stepsDiv.insertAdjacentHTML("beforeend", parts.join(""));
    stepsDiv.scrollTop = stepsDiv.scrollHeight;
}

function renderAgentStatus(log) {
    const st = AGENT_STATUS[log.status] || { label: log.status, cls: "" };
    $("#agent-meta").textContent = `${st.label} · ${(log.steps || []).length} 步 · ${log.total_time_s}s`;
    $("#agent-meta").className = "agent-meta " + st.cls;

    // final answer
    if (log.final_answer) {
        const out = $("#agent-answer");
        out.hidden = false;
        const html = log.final_answer
            .split("\n").map(l => l ? `<p>${escapeHtml(l)}</p>` : "").join("");
        out.innerHTML = `<h4>Agent 回答</h4>${html}`;
    }
}

function runAgent() {
    const goal = $("#agent-goal").value.trim();
    if (!goal) {
        $("#agent-meta").textContent = "请先输入目标";
        return;
    }
    try { localStorage.setItem(AGENT_GOAL_KEY, goal); } catch {}
    // 运行开始时收起辅助面板,把空间留给步骤链
    $("#agent-tools").hidden = true;
    $("#agent-tools-btn").classList.remove("active");
    $("#agent-history").hidden = true;
    $("#agent-history-btn").classList.remove("active");

    const btn = $("#agent-run-btn");
    const spinner = $("#agent-spinner");
    btn.disabled = true;
    spinner.hidden = false;
    $("#agent-meta").textContent = "Agent 运行中...";
    $("#agent-meta").className = "agent-meta";
    $("#agent-steps").innerHTML = "";
    $("#agent-answer").hidden = true;

    // 兜底:EventSource 不支持时 fallback fetch
    if (typeof EventSource === "undefined") {
        runAgentFallback(goal, btn, spinner);
        return;
    }

    const url = `/api/agent/stream?goal=${encodeURIComponent(goal)}&max_steps=8&max_total_time_s=30`;
    const es = new EventSource(url);
    _agentEventSource = es;

    const done = () => {
        if (_agentEventSource === es) _agentEventSource = null;
        es.close();
        btn.disabled = false;
        spinner.hidden = true;
    };

    es.addEventListener("step", (e) => {
        let step;
        try { step = JSON.parse(e.data); } catch { return; }
        renderAgentStep(step);
    });

    es.addEventListener("status", (e) => {
        let log;
        try { log = JSON.parse(e.data); } catch { done(); return; }
        renderAgentStatus(log);
        done();
    });

    es.addEventListener("error", (e) => {
        let msg = "连接断开";
        try {
            const data = JSON.parse(e.data || "{}");
            msg = data.message || msg;
        } catch {}
        $("#agent-meta").textContent = `运行失败: ${msg}`;
        $("#agent-meta").className = "agent-meta agent-err";
        done();
    });

    es.onerror = () => {
        // 如果连接立即失败(404/CORS 等),可能是 endpoint 没起好
        if (es.readyState === EventSource.CONNECTING) {
            // 给一个友好提示,等 SSE error 事件处理
        } else {
            done();
        }
    };
}

async function runAgentFallback(goal, btn, spinner) {
    try {
        const res = await fetch("/api/agent/run", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ goal, max_steps: 8, max_total_time_s: 30 }),
        });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || `HTTP ${res.status}`);
        }
        const log = await res.json();
        (log.steps || []).forEach(renderAgentStep);
        renderAgentStatus(log);
    } catch (e) {
        $("#agent-meta").textContent = `运行失败: ${e.message}`;
        $("#agent-meta").className = "agent-meta agent-err";
    } finally {
        btn.disabled = false;
        spinner.hidden = true;
    }
}
