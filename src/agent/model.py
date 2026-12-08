"""Agent 模型层:约定 JSON 调用格式。

每一步模型输出二选一:
- tool_call: {"action": "tool_call", "tool": "xxx", "params": {...}}
- final:     {"action": "final", "answer": "..."}

实验环境无真实 LLM key 时用 mock LLM,按规则选择工具。
后续接入真实 LLM 只需替换 call() 的内部实现。
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Optional

from src.agent.tools import (
    ToolSchema,
    describe_tools_for_prompt,
    get_tool,
    list_tools,
)


# ---------- Agent 消息 ----------

@dataclass
class AgentMessage:
    role: str          # "system" / "user" / "assistant" / "tool"
    content: str
    extra: dict = field(default_factory=dict)  # 存 tool_call 元信息


# ---------- 模型响应解析 ----------

class ModelParseError(ValueError):
    """模型输出解析失败。"""


def parse_model_output(text: str) -> dict:
    """解析模型输出为标准 dict: {action: tool_call|final, ...}。

    允许模型输出自然语言包 JSON,也允许纯 JSON。
    """
    text = text.strip()
    # 1. 直接 json.loads
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        # 2. 尝试从 ```json``` 或 ``` ``` 中提取
        m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
        if m:
            try:
                obj = json.loads(m.group(1).strip())
            except json.JSONDecodeError:
                # 3. 大括号包裹
                m2 = re.search(r"\{[\s\S]*\}", text)
                if not m2:
                    raise ModelParseError(f"无法解析模型输出: {text[:100]}")
                try:
                    obj = json.loads(m2.group())
                except json.JSONDecodeError:
                    raise ModelParseError(f"无法解析模型输出: {text[:100]}")
        else:
            # 3. 直接抓大括号
            m2 = re.search(r"\{[\s\S]*\}", text)
            if not m2:
                raise ModelParseError(f"无法解析模型输出: {text[:100]}")
            try:
                obj = json.loads(m2.group())
            except json.JSONDecodeError:
                raise ModelParseError(f"无法解析模型输出: {text[:100]}")

    # 4. 兼容自然语言格式: "我将调用工具 xxx,参数 yyy"
    # 有些模型不用 JSON,退回到这里
    action = obj.get("action", "")
    if action not in ("tool_call", "final"):
        # 尝试容错:有 tool 字段就是 tool_call
        if obj.get("tool"):
            action = "tool_call"
            obj["action"] = action
        elif obj.get("answer") or obj.get("final") or obj.get("result"):
            action = "final"
            obj["action"] = action
            obj.setdefault("answer", obj.get("final") or obj.get("result", ""))
        else:
            raise ModelParseError(f"缺少 action 字段: {list(obj.keys())}")

    if action == "tool_call":
        if not obj.get("tool"):
            raise ModelParseError("tool_call 缺少 'tool' 字段")
        obj.setdefault("params", {})
    if action == "final" and not obj.get("answer"):
        obj["answer"] = obj.get("final", "")

    return obj


# ---------- 系统提示词 ----------

def build_system_prompt(tools: list[ToolSchema] | None = None) -> str:
    tools = tools or list_tools()
    return f"""你是 AI 编程助手的 Agent,可以调用工具来帮助完成编程任务。

每次回复必须是合法 JSON,二选一格式:

{{"action": "tool_call", "tool": "工具名", "params": {{"参数1": "值1"}}}}
{{"action": "final", "answer": "你的最终回答,用中文写完整内容"}}

规则:
1. 收到工具结果后,可以继续调用其他工具,或给出 final 回答
2. 不要解释自己的思考过程,不要输出 JSON 以外的文字
3. 参数类型必须与工具 Schema 一致
4. 如果工具执行出错,把错误信息纳入考虑,可以换参数重试或换工具
5. 最多执行步数由 Harness 控制,不要超出

{describe_tools_for_prompt()}
"""


# ---------- Mock LLM(实验无真实 key 时使用) ----------

class MockLLM:
    """规则驱动的 mock:根据目标关键词和工具结果选工具或结束。

    规则(用 if/elif 表达,替换真实 LLM 的推理):
    - 目标含 "知识库" / "架构" / "RAG" / "API" → kb_search
    - 目标含 "统计" / "行数" / "代码" + code 可用 → code_stats
    - 目标含 "时间" / "几点" → get_current_time
    - 目标含 "摘要" / "总结" → summarize_text
    - 工具失败 / 工具已调用过 → 给出 final
    - 已经走过一轮工具调用且结果 ok → 汇总 final
    """

    def __init__(self):
        self._tool_call_count = 0
        self._called_tools: set[str] = set()

    def reset(self):
        self._tool_call_count = 0
        self._called_tools.clear()

    def call(self, messages: list[AgentMessage]) -> str:
        """输入完整消息历史,输出模型下一步决策(JSON 字符串)。

        支持 goal 里的 INJECT 指令(前缀 [INJECT:...])用于测试。
        """
        self._tool_call_count += 1

        # 提取最后一个 user 消息当目标
        goal = ""
        for m in reversed(messages):
            if m.role == "user":
                goal = m.content
                break

        # --- INJECT 指令(测试用) ---
        inject = ""
        if "[INJECT:" in goal:
            m = re.search(r"\[INJECT:([a-z_]+)(?:\s*(.+?))?\]", goal)
            if m:
                inject = m.group(1)
                goal = re.sub(r"\[INJECT:[a-z_]+(?:\s*.+?)?\]", "", goal).strip()

        # 已调用过的工具:把所有 assistant 的 tool_call 都算
        for m in messages:
            if m.role == "assistant":
                try:
                    obj = json.loads(m.content)
                    if obj.get("action") == "tool_call" and obj.get("tool"):
                        self._called_tools.add(obj["tool"])
                except Exception:
                    pass

        # --- INJECT:param_error — 故意给非法参数,重试一次后 final ---
        if inject == "param_error":
            # 数一下历史里已经调过多少次 kb_search
            kb_count = 0
            for m in messages:
                if m.role == "assistant":
                    try:
                        obj = json.loads(m.content)
                        if obj.get("action") == "tool_call" and obj.get("tool") == "kb_search":
                            kb_count += 1
                    except Exception:
                        pass
            # 也数一下 tool 结果里 status=param_error 的(非法那次)
            param_err_seen = False
            for m in messages:
                if m.role == "tool":
                    try:
                        obj = json.loads(m.content)
                        if obj.get("status") == "param_error":
                            param_err_seen = True
                    except Exception:
                        pass

            if kb_count == 0:
                # 第一次:故意非法
                self._called_tools.add("kb_search")
                return json.dumps({
                    "action": "tool_call",
                    "tool": "kb_search",
                    "params": {"query": "RAG", "top_k": 999},  # 非法
                }, ensure_ascii=False)
            if kb_count == 1:
                # 第二次:合法重试
                return json.dumps({
                    "action": "tool_call",
                    "tool": "kb_search",
                    "params": {"query": "RAG", "top_k": 3},
                }, ensure_ascii=False)
            # 第三次:final
            return json.dumps({
                "action": "final",
                "answer": "参数校验演示:\n- 第一次故意 top_k=999 触发 param_error\n- 第二次用合法 top_k=3 成功\n\n工具调用已验证参数边界生效。",
            }, ensure_ascii=False)

        # --- INJECT:timeout_in_tool — 故意让下一个工具超时 ---
        # 通过让 goal 包含 timeout_in_tool,配合 harness 里 per_model_call_s 较小来触发

        # --- INJECT:force_final_next — 下一步必须 final ---
        # (不需要显式 inject,步数上限时 mock 可能自动 final)

        # --- INJECT:two_tools — 先调 kb_search 再 get_current_time ---
        if inject == "two_tools":
            if "kb_search" not in self._called_tools:
                self._called_tools.add("kb_search")
                return json.dumps({
                    "action": "tool_call",
                    "tool": "kb_search",
                    "params": {"query": "架构", "top_k": 2},
                }, ensure_ascii=False)
            if "get_current_time" not in self._called_tools:
                self._called_tools.add("get_current_time")
                return json.dumps({
                    "action": "tool_call",
                    "tool": "get_current_time",
                    "params": {},
                }, ensure_ascii=False)

        # --- INJECT:confirm_test — 故意调 delete_demo_data ---
        if inject == "confirm_test":
            if "delete_demo_data" not in self._called_tools:
                self._called_tools.add("delete_demo_data")
                return json.dumps({
                    "action": "tool_call",
                    "tool": "delete_demo_data",
                    "params": {"target": "temp_cache"},
                }, ensure_ascii=False)

        # --- INJECT:model_timeout — 模型调用故意 sleep 触发 harness 超时 ---
        if inject == "model_timeout":
            time.sleep(2.0)   # 远大于 harness.per_model_call_s
            return json.dumps({
                "action": "final",
                "answer": "（超时后不会走到这里）",
            }, ensure_ascii=False)
        # 也拼上前面的历史里 tool 结果(防止 mock 做出与已调用工具冲突的决策)
        tool_results = []
        for m in messages:
            if m.role == "tool":
                try:
                    obj = json.loads(m.content)
                    tool_results.append(obj.get("status", "?"))
                except Exception:
                    pass

        tool_set = {t.name for t in list_tools()}

        # --- 规则:决定调用什么工具 ---
        def _pick() -> Optional[tuple[str, dict]]:
            g = goal.lower()

            # 1. 时间相关
            if any(k in g for k in ("时间", "几点", "当前时间", "日期", "今天", "几点了")):
                if "get_current_time" not in self._called_tools:
                    return ("get_current_time", {})

            # 2. 知识库相关
            if any(k in g for k in ("知识库", "架构", "rag", "api", "工具调用", "harness", "agent", "代码模式")):
                if "kb_search" not in self._called_tools:
                    query = re.sub(r"[^\w\u4e00-\u9fff]+", " ", goal).strip()[:30] or "RAG"
                    return ("kb_search", {"query": query, "top_k": 3})

            # 3. 代码统计
            code_hint = ""
            for m in reversed(messages):
                if m.role == "user" and ("```" in m.content or "def " in m.content or "function" in m.content):
                    code_hint = m.content
                    break
            if ("统计" in goal or "行数" in goal or "分析" in goal) and code_hint and "code_stats" not in self._called_tools:
                # 截取一段代码
                code_match = re.search(r"```[\w]*\n([\s\S]*?)```", code_hint)
                if code_match:
                    return ("code_stats", {"code": code_match.group(1)[:500]})
                elif "def " in code_hint or "function" in code_hint:
                    return ("code_stats", {"code": code_hint[:500]})

            # 4. 摘要
            if any(k in g for k in ("摘要", "总结", "简述")) and "summarize_text" not in self._called_tools:
                # 找一段长文本(比如 kb_search 结果)
                for m in reversed(messages):
                    if m.role == "tool":
                        try:
                            obj = json.loads(m.content)
                            if obj.get("tool") == "kb_search":
                                text = ""
                                for item in obj.get("result", {}).get("items", []):
                                    text += item.get("content_preview", "") + "。"
                                if len(text) > 10:
                                    return ("summarize_text", {"text": text[:2000]})
                        except Exception:
                            pass

            return None

        picked = _pick()

        # 已经调过的工具不再重复调
        if picked and picked[0] in self._called_tools:
            picked = None

        if picked:
            self._called_tools.add(picked[0])
            return json.dumps({
                "action": "tool_call",
                "tool": picked[0],
                "params": picked[1],
            }, ensure_ascii=False)

        # 没工具可调 → 给 final
        # 把已有 tool 结果串一下
        summary_parts = []
        for m in messages:
            if m.role == "tool":
                try:
                    obj = json.loads(m.content)
                    tool = obj.get("tool", "")
                    status = obj.get("status", "?")
                    if status == "ok":
                        r = obj.get("result", {})
                        if tool == "kb_search":
                            items = r.get("items", [])
                            if items:
                                summary_parts.append(f"知识库检索({r.get('query','')})返回 {len(items)} 条相关片段,最相关来源: {items[0].get('source','')}")
                        elif tool == "code_stats":
                            summary_parts.append(f"代码统计: {r.get('total_lines','?')} 行,推测语言 {r.get('language_guess','?')}")
                        elif tool == "get_current_time":
                            summary_parts.append(f"当前时间 {r.get('iso','')}")
                        elif tool == "summarize_text":
                            summary_parts.append(f"摘要: {r.get('summary','')}")
                    elif status == "param_error":
                        summary_parts.append(f"工具 {tool} 参数错误: {obj.get('message','')}")
                    elif status == "error":
                        summary_parts.append(f"工具 {tool} 执行异常: {obj.get('message','')}")
                except Exception:
                    pass

        answer_lines = [f"任务目标:{goal}", ""]
        if summary_parts:
            answer_lines.append("工具执行结果汇总:")
            for p in summary_parts:
                answer_lines.append(f"- {p}")
        else:
            answer_lines.append("(未调用任何工具)")
        answer_lines.append("")
        answer_lines.append("以上是基于工具调用得到的分析结论。")

        return json.dumps({
            "action": "final",
            "answer": "\n".join(answer_lines),
        }, ensure_ascii=False)


# ---------- Agent 主类 ----------

class AgentModel:
    """Agent 模型封装:mock + 可选真实 LLM。"""

    def __init__(self, use_real_llm: bool = False):
        self.mock = MockLLM()
        self.use_real_llm = use_real_llm
        # 真实 LLM 接口占位:后续接入 LlmService
        self._last_latency_ms = 0.0

    def call(self, messages: list[AgentMessage]) -> tuple[dict, float]:
        """返回 (parsed_response, latency_ms)。"""
        t0 = time.perf_counter()

        if self.use_real_llm:
            # TODO: 接入真实 LLM
            # text = real_llm.chat(build_system_prompt(), messages)
            # 解析同 parse_model_output(text)
            text = self.mock.call(messages)
        else:
            text = self.mock.call(messages)

        self._last_latency_ms = (time.perf_counter() - t0) * 1000
        try:
            parsed = parse_model_output(text)
        except ModelParseError as e:
            parsed = {
                "action": "final",
                "answer": f"模型输出无法解析为 JSON: {e}",
            }
        return parsed, self._last_latency_ms

    def reset(self):
        self.mock.reset()
