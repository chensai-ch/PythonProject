"""降级分析:未配置模型或调用失败时,用本地静态规则产出可用的 Markdown 结果。

与 LLM 调用完全解耦,便于单独测试与替换;输出小节与真实模式保持一致。
"""
import re


def analyze(code: str, language: str, mode: str, target: str | None = None) -> str:
    """按模式生成降级结果;mode 非法时返回空串。"""
    if mode == "explain":
        return _explain(code, language)
    if mode == "bugs":
        return _bugs(code, language)
    if mode == "tests":
        return _tests(code, language)
    if mode == "convert":
        return _convert(code, language, target or "Python")
    return ""


def _explain(code: str, language: str) -> str:
    lines = code.strip().splitlines()
    funcs = re.findall(r"(?:def|function|public\s+\w+\s+|const\s+\w+\s*=|let\s+\w+\s*=|var\s+\w+\s*=)\s*(\w+)", code)
    summary_parts = []
    summary_parts.append(f"## 代码解释\n")
    summary_parts.append(f"**语言**: {language}\n**行数**: {len(lines)}\n")
    summary_parts.append("### 功能概述")
    summary_parts.append(f"这是一段 {language or '未识别'} 代码,包含 {len(funcs)} 个函数/方法定义。")
    if funcs:
        summary_parts.append(f"主要函数:{', '.join(funcs[:5])}")
    summary_parts.append("")
    summary_parts.append("### 关键逻辑")
    # 检测常见模式
    if re.search(r"\bfor\b", code):
        summary_parts.append("- 包含循环结构")
    if re.search(r"\bif\b|\belse\b", code):
        summary_parts.append("- 包含条件分支")
    if re.search(r"\breturn\b", code):
        summary_parts.append("- 有明确返回值")
    if re.search(r"class\b", code, re.IGNORECASE):
        summary_parts.append("- 包含类定义")
    summary_parts.append("")
    summary_parts.append("### 代码原文")
    summary_parts.append(f"```{language.lower() if language != 'auto' else ''}\n{code.strip()}\n```")
    return "\n".join(summary_parts)


def _bugs(code: str, language: str) -> str:
    bugs = []
    # 检测常见 Bug 模式
    if re.search(r"if\s*\(\s*\w+\s*=\s*\w+\s*\)", code):
        bugs.append("⚠️ [条件判断] 使用了赋值 `=` 而非比较 `==`/`===`,这会覆盖变量值")
    if re.search(r"null\s*==\s*\w+|\w+\s*==\s*null", code):
        bugs.append("⚠️ [空值检查] 使用 `== null` 不够严格,应使用 `=== null` 或推荐可选链")
    if re.search(r"except\s*:", code) and not re.search(r"except\s+\w+\s*:", code):
        bugs.append("⚠️ [异常处理] 裸 `except:` 会捕获所有异常,应指定异常类型")
    if re.search(r"\.append\([^)]*\)\s*for\s*\w+", code):
        bugs.append("⚠️ [列表构造] 可用列表推导式替代 append+for,更简洁高效")
    if re.search(r"print\s*\(.*\)", code) and not re.search(r"logging", code):
        bugs.append("💡 [调试遗留] 生产代码中应使用 logging 而非 print")
    if re.search(r"TODO|FIXME|XXX|HACK", code, re.IGNORECASE):
        bugs.append("💡 [标记] 代码中含 TODO/FIXME,需后续处理")

    if not bugs:
        bugs.append("✅ 未发现明显缺陷(基于静态规则检测)")

    result = ["## Bug 排查\n"]
    result.append(f"**语言**: {language}\n")
    result.append("### 检测结果")
    result.extend(bugs)
    return "\n".join(result)


def _tests(code: str, language: str) -> str:
    lang_key = language.lower() if language != "auto" else "python"
    result = ["## 单元测试\n"]
    result.append(f"**目标语言**: {language}\n")
    result.append("### 建议测试框架")
    if lang_key in ("python",):
        result.append("- pytest")
    elif lang_key in ("javascript", "typescript"):
        result.append("- Jest")
    elif lang_key in ("java",):
        result.append("- JUnit 5")
    result.append("")
    result.append("### 测试用例建议")
    result.append("1. **正常路径**:输入符合预期的数据,验证返回值")
    result.append("2. **边界条件**:空输入、零值、极大值")
    result.append("3. **异常输入**:类型错误、越界、None/null")
    result.append("")
    result.append("### 测试代码骨架")
    result.append(f"```{lang_key}\n# 自动生成的测试骨架\n# TODO: 替换为真实断言\n")
    funcs = re.findall(r"(?:def|function|public\s+\w+\s+)\s*(\w+)", code)
    if funcs:
        for fn in funcs:
            result.append(f"# def test_{fn.lower()}_normal(): pass")
            result.append(f"# def test_{fn.lower()}_edge(): pass")
            result.append(f"# def test_{fn.lower()}_error(): pass")
    result.append("```")
    return "\n".join(result)


def _convert(code: str, src: str, dst: str) -> str:
    result = ["## 代码转换\n"]
    result.append(f"**{src} → {dst}**\n")
    result.append("### 语法差异说明")
    result.append(f"- 声明:{src} 常见声明 → {dst} 对应方式")
    result.append(f"- 注释风格:{src} → {dst}")
    result.append(f"- 字符串插值:{src} 方式 → {dst} 方式")
    result.append("")
    result.append("### 转换结果(模拟)")
    result.append(f"```{dst.lower()}\n// 转换后的 {dst} 代码\n// TODO: 接入 LLM 后输出真实转换\n```")
    result.append("")
    result.append("### 手动调整点")
    result.append("- 第三方库映射")
    result.append("- 异步 API 差异")
    return "\n".join(result)
