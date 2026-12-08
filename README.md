# 轻量化 AI 编程助手

基于 Web 前端 + FastAPI + LLM 的编程助手,支持代码解释/Bug 排查/单元测试建议/代码转语言 + RAG 知识库检索 + Agent 循环(SSE 流式)。

**版本:0.3.0**

项目提供两个入口:纯前端的文本工具首页(`/`)与 AI 编程助手主界面(`/assistant`)。

## 技术栈
- 前端:原生 HTML / CSS / JavaScript(无框架,内置极简 Markdown 渲染器 + EventSource SSE 客户端)
- 后端:FastAPI + Uvicorn + Jinja2 + httpx(异步 HTTP 客户端)
- 模型层:OpenAI 兼容接口(DeepSeek 默认),无 API Key 时降级高质量 Mock
- Agent:自研 Harness + ThreadPoolExecutor 超时 + 每步 on_step 回调

## 环境变量(可选,全部有默认值)

项目启动时会自动读取根目录 `.env`。**页面「⚙ 模型设置」保存的配置优先级最高**,其次是环境变量,最后是预设默认值。

| 变量 | 默认 | 说明 |
|---|---|---|
| `LLM_API_KEY` | (空) | API Key;留空且端点为本地地址时可走无鉴权开源模型 |
| `LLM_API_BASE` | `https://openrouter.ai/api/v1` | API 端点(OpenAI 兼容);本地 Ollama 用 `http://127.0.0.1:11434/v1` |
| `LLM_MODEL` | `cohere/north-mini-code:free` | 模型名;本地端点可填 `qwen2.5-coder:7b` |
| `LLM_TIMEOUT` | `120` | 单次调用超时(秒) |
| `CORS_ORIGINS` | (空) | 跨域白名单(逗号分隔);留空则同源且不允许携带凭证 |
| `RATE_LIMIT_EXPENSIVE` | `30` | 昂贵端点每 IP 每 60 秒上限 |
| `RATE_LIMIT_READ` | `120` | 只读端点每 IP 每 60 秒上限 |
| `TRUST_PROXY` | `0` | 置 1 才信任 `X-Forwarded-For`(仅在可信反向代理后开启) |
| `API_AUTH_TOKEN` | (空) | 访问令牌;留空不启用认证 |

## 安全说明

| 措施 | 实现位置 | 说明 |
|---|---|---|
| 安全响应头 | [security.py](src/security.py) | CSP(`script-src 'self'`,禁内联脚本)、nosniff、X-Frame-Options=DENY、Referrer-Policy、Permissions-Policy |
| 接口禁缓存 | [security.py](src/security.py) | `/api/*` 统一返回 `Cache-Control: no-store`,避免代理/浏览器缓存代码与分析结果;静态资源不受影响 |
| 限流 | [security.py](src/security.py) | 进程内滑动窗口,按 IP + 路径计数,超额返回 429 + `Retry-After`;`TRUST_PROXY` 按可信跳数从 XFF 右侧取真实 IP,防止伪造绕过 |
| 访问认证 | [security.py](src/security.py) | 可选 `API_AUTH_TOKEN`;支持 `X-API-Token` / `Bearer` / SSE 的 `?token=`;常量时间比较防时序攻击 |
| 日志脱敏 | [security.py](src/security.py) | uvicorn 访问日志中的 `?token=` 自动替换为 `?token=***`,避免令牌落盘 |
| CORS | [app.py](src/app.py) | 默认同源;白名单模式才开启 `allow_credentials` |
| 敏感信息脱敏 | [redact.py](src/services/redact.py) | 发往模型前用确定性正则掩码邮箱、手机号、身份证号、API Key、Bearer 令牌与口令赋值;保留代码结构,原始值不离开本机;命中时通过 `warnings` 告知用户 |
| 提示词注入防护 | [prompt_guard.py](src/services/prompt_guard.py) + [prompts.py](src/services/prompts.py) | 用户代码/检索文档包进显式标签;规则检测覆盖指令、索要系统提示、角色切换、命令诱导、凭据外泄;命中不拒绝请求,只加固提示词并提示 |
| 输出泄露检查 | [prompt_guard.py](src/services/prompt_guard.py) | 检查结果是否回显系统提示或内部标签,命中标记 `OUTPUT_LEAK`,提示不可直接使用 |
| 输出结构校验与兜底 | [output_check.py](src/services/output_check.py) / [output_normalize.py](src/services/output_normalize.py) | 按模式检查必需小节,缺失时给 `warnings`;只补齐带标注的占位小节,不编造内容 |
| 本地代码预检 | [code_precheck.py](src/services/code_precheck.py) | 调用模型前离线提取结构、扫描常见风险并给出带行号线索,毫秒级、可离线 |
| 任务状态 | [task_log.py](src/services/task_log.py) | `task_id` 拦截重复提交;取消只标记意图,迟到结果丢弃;状态追加到 `logs/tasks.jsonl` |
| 上传校验 | [knowledge_base.py](src/services/knowledge_base.py) | 拒绝 `..` 穿越、控制字符、不可见格式字符、Windows 保留设备名、超长(>64)、与内置文档重名 |
| XSS 防护 | [markdown.js](src/static/js/markdown.js) | Markdown 渲染统一走 `escapeHtml`(含引号,防属性注入);知识库/Agent/历史内容同样转义 |
| 入参校验 | [schemas.py](src/api/schemas.py) | 代码 ≤10000 字符、语言名 ≤50 且禁控制字符/换行、检索词 ≤200、`top_k` 1–10、`task_id` 仅字母数字下划线连字符 |
| 磁盘占用上限 | [harness.py](src/agent/harness.py) | Agent 运行日志只保留最近 200 份,防止无限增长 |
| 并发安全 | [stats.py](src/services/stats.py) | 统计计数器加锁,避免多线程丢失更新 |
| 异常兜底 | [errors.py](src/api/errors.py) | 422 转中文提示;500 只返回通用消息,完整 stack trace 仅进日志 |
| 提示 | 部署前请检查 | `run.py` 默认绑定 `127.0.0.1`,不要直接暴露到公网 |

## 安装

```bash
python -m venv .venv
.venv\Scripts\activate         # Windows
pip install -r requirements.txt
```

## 运行

```bash
python run.py
```

浏览器访问 http://127.0.0.1:8000:

- `/` 文本工具首页(字数统计、大小写、JSON 格式化等,纯浏览器本地处理)
- `/assistant` AI 编程助手主界面
- `/docs` FastAPI 自动生成的接口文档

### 接入模型(页面设置,推荐)

右上角 **⚙ 模型设置** 内置 5 种接入方式,选择后自动填好地址与模型,填写 Key 后可先「测试连接」再保存:

| 接入方式 | 端点 | 默认模型 | Key |
|---|---|---|---|
| OpenRouter(默认,在线免费开源) | `https://openrouter.ai/api/v1` | `cohere/north-mini-code:free` | 需要(免费注册获取) |
| SiliconFlow | `https://api.siliconflow.cn/v1` | `Qwen/Qwen2.5-7B-Instruct` | 需要 |
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` | 需要 |
| Ollama(本地) | `http://127.0.0.1:11434/v1` | `qwen2.5-coder:7b` | 不需要 |
| 自定义 | 任意 OpenAI 兼容 `/v1` | 自填 | 本地地址可不填 |

设置保存在本地 `data/llm_settings.json`(已加入 `.gitignore`),不会提交。

### 本地开源模型(Ollama,无需 API Key)

```bash
winget install Ollama.Ollama      # 安装(Ollama 提供 OpenAI 兼容接口)
ollama pull qwen2.5-coder:7b      # 拉取开源代码模型
ollama serve                      # 启动本地服务,默认 127.0.0.1:11434
```

服务启动后在 **⚙ 模型设置** 里选择「Ollama · 本地模型」并保存即可(地址/模型已自动填好,Key 留空)。

也可用 `.env` 覆盖(适合部署,`.env` 不会被提交):

```ini
LLM_API_BASE=http://127.0.0.1:11434/v1
LLM_MODEL=qwen2.5-coder:7b
LLM_API_KEY=
LLM_TIMEOUT=120
```

代码分析 / RAG 问答会自动走所选模型;模型服务未启动或 Key 无效时会回退为 Mock 回答并在结果顶部提示原因。

## 功能一览

| 模块 | 入口 | 说明 |
|---|---|---|
| 文本工具 | 首页 `/` | 字数统计、大小写转换、JSON 格式化、URL 编码、Base64、文本清洗;全部在浏览器本地完成,不发起网络请求 |
| 代码分析 | 主界面 `/assistant` | 4 种模式各自独立界面(标题/提示/示例/结果互不覆盖,输入代码跨模式继承),支持 LLM + Mock 降级 |
| 任务状态 | 自动生成 `task_id` | 重复提交返回 409;可取消等待(迟到结果丢弃);状态写入 `logs/tasks.jsonl` |
| 模型设置 | ⚙ 按钮 | 本地 Ollama / OpenRouter / SiliconFlow / DeepSeek / 自定义 OpenAI 兼容接口;可测试连接、保存到本地,按提供商自动填地址与模型 |
| RAG 知识库 | 📚 按钮 | 内置资料 + 上传 .md/.txt 文件,TF-IDF 关键词检索 |
| Agent 面板 | 🤖 按钮 | 输入目标或点快捷目标 → SSE 流式展示每一步工具调用 → 最终回答;「可用工具」查看工具/参数与只读标记,「最近运行」可查看并回放历史 run 详情;自动记住上次目标 |
| 运行统计 | /api/stats | 每类分析的调用次数、耗时、错误率 |
| 历史记录 | 🕘 按钮 | localStorage 本地保存最近 20 条分析结果 |
| 界面缩放 | Ctrl+滚轮 | 输入区调编辑器字号(11–24px)、输出区调结果字号(11–22px)、其他区域缩放整页(80%–150%);各档位独立记忆,图标与工具栏等比缩放不错位 |

## 项目结构

```
src/
  app.py                      # FastAPI 入口:中间件装配 + 路由挂载 + 模板渲染
  config.py                   # .env 轻量加载(无第三方依赖)
  security.py                 # 安全响应头 + 限流 + API Token + 访问日志脱敏
  api/
    schemas.py                # Pydantic 请求/响应模型(AnalysisMode 枚举)
    errors.py                 # 统一错误处理(422 中文提示 + 500 兜底)
    routes.py                 # /api/analyze, /api/languages, /api/bootstrap, /api/stats, /api/tasks
    rag_routes.py             # /api/rag/sources, /upload, /delete, /retrieve
    agent_routes.py           # /api/agent/run, /stream(SSE), /tools, /logs
    llm_routes.py             # /api/llm/settings, /api/llm/test(模型接入设置)
  agent/
    tools.py                  # 4 个工具(kb_search/code_stats/summarize_text/get_current_time)
    model.py                  # AgentModel + MockLLM + JSON 解析器
    harness.py                # Harness 主循环 + on_step hook + run_async
  services/
    llm_client.py             # httpx.AsyncClient 异步调用 OpenAI 兼容接口
    llm_settings.py           # 模型接入设置(预设/持久化/密钥脱敏)
    llm_service.py            # LLM 服务封装(真实调用 + Mock 降级 + RAG 增强)
    mock_analyzer.py          # 无模型或降级时的本地规则分析
    prompts.py                # system prompt 组装(标签隔离 + 注入加固)
    code_precheck.py          # 本地离线代码预检(结构提取 + 风险扫描)
    output_check.py           # 输出结构校验(warnings)
    output_normalize.py       # 输出缺失小节占位补齐(不编造)
    redact.py                 # 发往模型前的敏感信息脱敏
    prompt_guard.py           # 提示注入检测 + 输出泄露检查
    task_log.py               # 任务状态/取消标记/logs/tasks.jsonl
    knowledge_base.py         # 知识库切分/元数据/内置文档
    retriever.py              # TF-IDF 关键词检索器
    retriever_service.py      # 全局检索器单例(统一索引 + reload)
    rag_service.py            # RAG 链路(检索→上下文→LLM→带引用回答)
    stats.py                  # 运行统计
  templates/
    tools.html                # 文本工具首页
    index.html                # AI 编程助手主界面
  static/
    css/style.css             # 助手深色科技风样式
    css/tools.css             # 文本工具页样式
    js/markdown.js            # 极简 Markdown 渲染 + HTML 转义
    js/agent.js               # Agent 面板:SSE 运行、工具清单、历史回看
    js/settings.js            # 模型设置弹窗:预设切换、保存、测试连接
    js/app.js                 # 主界面交互逻辑(模式/编辑/结果/知识库/历史)
    js/tools.js               # 文本工具页逻辑(本地处理)
    js/theme-init.js          # 主题预初始化(外提以满足 CSP)
run.py                        # 启动入口(含热重载)
launcher.py                   # 一键启动器(本地版/网页版/停止,可打包 exe)
AI编程助手.spec                # PyInstaller 打包配置
requirements.txt              # 运行依赖(固定版本)
requirements-dev.txt          # 开发/测试依赖
.env.example                  # 环境变量样例
pytest.ini                    # pytest 配置
```

## 测试

测试套件位于本地 `tests/` 目录,未纳入仓库。开发时可安装 `requirements-dev.txt` 后运行:

```bash
pip install -r requirements-dev.txt
python -m pytest
```

## API 端点

### 代码分析
- `GET  /api/languages` 支持的语言列表
- `GET  /api/bootstrap` 首屏初始化(语言列表 + 统计,减少往返)
- `POST /api/analyze` 代码分析
  ```json
  {"code": "def f(x): return x+1", "language": "Python", "mode": "explain", "task_id": "t-1"}
  ```
  `mode`: `explain` | `bugs` | `tests` | `convert`(convert 需附加 `target_language`)
  `task_id` 可选,用于重复提交拦截与取消;响应 `warnings` 会列出脱敏、注入检测、输出泄露、结构缺失、模型降级等提示
- `POST /api/tasks/{task_id}/cancel` 标记取消(不中止已发出的模型请求,迟到结果丢弃)
- `GET  /api/tasks/{task_id}` 查询任务状态
- `GET  /api/stats` 运行统计

### RAG 知识库
- `GET    /api/rag/sources` 列出所有文档 + 片段统计
- `POST   /api/rag/upload` 上传 .md/.txt(≤1MB)
- `DELETE /api/rag/sources/{source}` 删除用户上传的文档(内置文档不可删)
- `POST   /api/rag/retrieve` 关键词检索(top_k 片段)

### Agent
- `POST /api/agent/run` 阻塞式 RunLog JSON(调试用)
- `GET  /api/agent/stream` **SSE 流式**,实时推送每一步
  ```
  curl -N "http://127.0.0.1:8000/api/agent/stream?goal=查询RAG架构&max_steps=8"
  ```
  SSE 事件类型:`step` (每步完成) / `status` (最终完整 RunLog) / `error`
- `GET  /api/agent/tools` 列出工具 Schema
- `GET  /api/agent/logs?limit=10` 列出最近 run 摘要(按 mtime 只解析所需日志)
- `GET  /api/agent/logs/{run_id}` 读取单次运行完整日志(run_id 严格校验,非法返回 404)

### 模型设置
- `GET  /api/llm/settings` 当前生效配置(Key 脱敏为 `****abcd`)+ 全部预设 + 是否可用
- `PUT  /api/llm/settings` 保存配置,请求体:
  ```json
  {"provider": "ollama", "api_base": "http://127.0.0.1:11434/v1",
   "model": "qwen2.5-coder:7b", "api_key": "", "timeout": 120}
  ```
  `api_key` 省略或为 `null` 表示沿用已保存的 Key;空字符串表示清空。
- `POST /api/llm/test` 用提交的表单值发一次最小请求,返回 `{ok, model, latency_ms, preview}` 或 `{ok:false, error}`(不落盘,超时上限 60s)

## SSE 线程安全说明

SSE endpoint 内部用 `threading.Queue` 桥接:
- `harness.run()` 在 `asyncio.to_thread` 默认线程池执行
- `on_step` 回调(跨线程)直接调 `queue.put_nowait`(线程安全)
- generator 用 `asyncio.to_thread(queue.get)` 取事件,不阻塞事件循环

Agent 内部模型调用也用了 `ThreadPoolExecutor + timeout` 模式,避免 `run_async` 线程互相卡死。

## 生产化加固清单

- [x] CORSMiddleware(默认同源;`CORS_ORIGINS` 白名单,通配时不开启 credentials)
- [x] 全局 ExceptionHandler(兜底 500,不泄露 stack trace)
- [x] 请求计时中间件(API 请求自动记录状态码 + 耗时)
- [x] `logging.basicConfig` 统一日志格式
- [x] httpx 异步调用,不阻塞 FastAPI 事件循环
- [x] 无 API Key 时自动降级 Mock,服务仍可用
- [x] Agent run 每步超时 + 总时限 + 步数上限三重保护
- [x] 检索器统一管理(`retriever_service`),上传/删除文档全局生效;统计直接复用索引,不再每次请求重新切分全文
- [x] 上传/删除的写盘与索引重建放到线程池,避免阻塞事件循环
- [x] 本地测试套件(142 个用例,覆盖 retriever / llm / rag / tools / harness / 安全;测试文件不随仓库分发)
- [x] 环境变量样例 `.env.example` + 开发依赖 `requirements-dev.txt`
- [x] 安全响应头(CSP / nosniff / X-Frame-Options / Referrer-Policy / Permissions-Policy)
- [x] 接口响应 `Cache-Control: no-store`,防止代码/分析结果被缓存
- [x] 按客户端 IP 滑动窗口限流(昂贵端点 30 次/分,只读 120 次/分,超额 429 + Retry-After)
- [x] 知识库检索结果全量 HTML 转义(修复存储型 XSS)
- [x] 上传文档名校验(拒绝 `..` 路径穿越、控制字符、不可见格式字符、Windows 保留设备名、超长、与内置文档重名)
- [x] 上传内容编码兼容 UTF-8 / UTF-8 BOM / GBK / UTF-16,无法识别时报 400,不再静默转成乱码
- [x] CSP 禁止内联脚本(主题初始化脚本外提为 `theme-init.js`)
- [x] 认证(可选 API Token;`X-API-Token` / `Bearer` / SSE `?token=`,常量时间比较)
- [x] 提示词注入防护(用户代码与检索文档显式标签隔离)
- [x] 敏感信息脱敏(邮箱/手机号/身份证/API Key/Bearer/口令),并在 warnings 中提示
- [x] 提示注入检测(用户输入 + 检索资料)与输出泄露检查
- [x] 输出结构校验 + 缺失小节占位兜底(不编造内容)
- [x] 任务级状态:重复提交拦截、取消标记、迟到结果丢弃
- [x] 运行依赖固定版本(requirements.txt)
- [x] 入参长度与字符校验(语言名禁换行/控制字符,检索词与代码长度上限)
- [x] Agent 运行日志保留上限(默认 200 份),日志原子写入避免截断丢记录
- [x] 统计计数器并发加锁
- [ ] 真实 LLM SSE 流式输出(Agent 回答不阻塞)
- [ ] Embedding + 向量数据库替换 TF-IDF
- [ ] 多 Agent 分工(检索 / 分析 / 总结)
- [ ] 限流改用 Redis 共享计数(多实例部署时必需)
