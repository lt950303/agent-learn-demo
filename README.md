# Agent Lab

一个用 Python 学习 Coding Agent 的项目。React + TypeScript 负责对话界面，Vite 负责开发和构建。FastAPI 通过 LLM Gateway 调用 DeepSeek 或 OpenAI，并通过 SSE 把回复逐段发给浏览器。

**大模型网关文档**

- [架构设计](docs/04-大模型网关架构设计.md)
- [错误处理场景](docs/05-大模型网关错误处理场景.md)
- [功能截图](docs/06-大模型网关功能截图.md)

## 本地开发

所有命令均在仓库根目录执行。先完成下方的[首次安装](#首次安装)。如果还没有 `apps/api/.env`，复制 [apps/api/.env.example](apps/api/.env.example) 为 `apps/api/.env`，填写 `DEEPSEEK_API_KEY`。该文件已被 Git 忽略。

后端启动时加载这个文件，已有环境变量优先。网页默认选择 DeepSeek。要测试 OpenAI，请另外配置 `OPENAI_API_KEY`。修改配置后重启后端并刷新页面。

| 服务商 | 基础地址及默认值 | 默认模型 | 自动追加的路径 |
| --- | --- | --- | --- |
| `deepseek` | `DEEPSEEK_BASE_URL` · `https://api.deepseek.com` | `DEEPSEEK_MODEL` · `deepseek-v4-flash` | Flash 用 `/chat/completions`，V4 Pro 用 `/responses` |
| `openai` | `OPENAI_BASE_URL` · `https://api.openai.com/v1` | `OPENAI_MODEL` · `gpt-5.4` | `/responses` |

选择 DeepSeek 时，`deepseek-v4-pro` 使用 [OpenAI Responses 协议](https://api-docs.deepseek.com/guides/responses_api/)，请求仍发往 `DEEPSEEK_BASE_URL`，只使用 `DEEPSEEK_API_KEY`。Flash 和自定义模型沿用 Chat Completions。

基础地址决定密钥会发到哪里。使用已有 `apps/api/.env` 时，确认其中的地址是你信任的服务，并包含所需的版本路径。

**终端一 · FastAPI**

```sh
.venv/bin/python -m uvicorn src.main:app --reload --reload-dir apps/api --reload-dir packages
```

**终端二 · Vite**

```sh
npm --prefix apps/web run dev
```

打开 [Agent Lab 开发页](http://127.0.0.1:5173/)。Vite 支持热更新，并把 `/chat` 和 `/api` 请求代理到 `127.0.0.1:8000`。

输入框下方先选厂商，再选模型。选项来自 `GET /api/providers`，切换厂商时会选中该厂商配置的默认模型。按 Enter 发送，Shift + Enter 换行。生成时可以停止，结束后即可切换模型。

**测试模型切换**　先选 OpenAI，用 `gpt-5.4` 发送一个问题，再切换到 [`gpt-6.1-sol`](https://developers.openai.com/api/docs/models/gpt-6.1-sol) 发送相同的问题。对照两次回复上方的厂商和模型 ID，右上角「事件日志」也会保留每次选择。切换到 DeepSeek 可以验证跨厂商调用。可关闭「流式输出」验证一次性返回。

每次只向所选模型发送当前消息。点击「新对话」会清空页面中的对话和日志，保留当前选择。刷新页面会重新加载模型目录并恢复默认选择。

## 构建后用一个服务运行

先构建 React 页面，再启动 FastAPI。已在运行的后端若启动时没有构建产物，需要重启一次。

```sh
npm --prefix apps/web run build
.venv/bin/python -m uvicorn src.main:app --host 127.0.0.1 --port 8000
```

打开 [Agent Lab 构建版](http://127.0.0.1:8000/)。FastAPI 会从 `apps/web/dist` 提供页面和静态资源，此时可以关闭 Vite。修改前端后，重新构建即可更新这个页面。

## 首次安装

Python 版本要求为 3.9 及以上。按 [AGENTS.md](AGENTS.md) 约定，uv 负责工作区和锁文件，pip 负责安装。下面第一条命令仅在没有 `.venv` 时执行。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip "uv>=0.14,<0.15"
.venv/bin/python -m uv export --locked --all-packages --no-hashes -o .venv/requirements.txt
.venv/bin/python -m pip install -r .venv/requirements.txt
```

工作区内的 Python 包均以可编辑方式安装。网关源码直接放在 [packages/llm-gateway/src](packages/llm-gateway/src/)，由 [pyproject.toml](packages/llm-gateway/pyproject.toml) 映射为 `llm_gateway`。沿用旧目录结构下创建的虚拟环境时，运行一次 `.venv/bin/python -m pip install --no-deps -e ./packages/llm-gateway` 更新映射。

用 VS Code 打开仓库根目录时，Pylance 和 Pyright 通过 `typings/llm_gateway` 符号链接读取同一份网关源码。请保留这个链接，避免出现 `reportMissingImports`。

新增依赖时，修改所属成员的 `pyproject.toml`，运行 `.venv/bin/python -m uv lock`，再执行上面的导出和安装两条命令。将 `uv.lock` 与项目配置一起提交。

前端使用独立的 `package-lock.json`。建议用 Node.js 24 和 npm 安装依赖。

```sh
npm --prefix apps/web ci
```

## 代码入口

| 目录 | 职责 |
| --- | --- |
| [apps/web](apps/web/src/App.tsx) | React 对话界面、事件日志和 [SSE 客户端](apps/web/src/api.ts) |
| [apps/api](apps/api/src/main.py) | 组装 FastAPI 应用，注册接口并挂载已构建的页面 |
| [packages/llm-gateway](packages/llm-gateway/src/provider.py) | 按服务商和模型选择协议，将不同上游的回复转换为文本增量 |
| [tests](tests/) | 聊天接口、健康检查和静态页面测试 |

### 后端分层

后端源码位于 [apps/api/src](apps/api/src)。沿着一次对话请求可以依次阅读下面几个模块。

1. [api/router.py](apps/api/src/api/router.py) 注册路由，[api/chat.py](apps/api/src/api/chat.py) 处理 HTTP 请求，选择 JSON 或 SSE 响应。
2. [schemas/chat.py](apps/api/src/schemas/chat.py) 用 Pydantic 定义请求、单条事件和完整响应，校验字段与取值。
3. [services/chat.py](apps/api/src/services/chat.py) 选择 Provider，传入模型 ID，将统一的模型事件转换为聊天事件。两种响应共用同一条事件流，完整回复只拼接 `delta` 事件的文本。

[core/config.py](apps/api/src/core/config.py) 集中管理应用名称、接口前缀和前端构建目录。[playground.py](apps/api/src/playground.py) 在 API 路由注册后挂载静态页面。

### 从 Provider 找到 Adapter

先读[工厂函数](packages/llm-gateway/src/providers.py)，再读 [Provider.events](packages/llm-gateway/src/provider.py) 的模型选择和[执行器](packages/llm-gateway/src/executor.py)的协议分发。以下代码可在仓库根目录离线运行。

```sh
.venv/bin/python - <<'PY'
from llm_gateway import create_provider, provider_ids

for provider_id in provider_ids():
    provider = create_provider(provider_id, env={})
    for model in provider.models:
        adapter = provider.adapters[model.api]
        print(provider.id, model.id, model.api, type(adapter).__name__)
PY
```

实际调用时，使用 `create_provider("deepseek", os.environ)` 创建带配置的 Provider，在异步函数中用 `async for text in provider.stream("你好", model_id="deepseek-v4-flash")` 读取正文。环境变量由调用方加载。Provider 自动选择[适配器](packages/llm-gateway/src/adapters.py)。

### 调用结果与异常

需要区分完整回答、截断、工具请求和失败时，使用 `Provider.events()`。下面的代码放在异步函数中，假设已创建 `provider`。可直接 `await provider.events("你好").result()`，也可以边读边显示。

```python
async with provider.events("你好") as stream:
    async for event in stream:
        if event.type == "delta":
            print(event.text, end="", flush=True)
    result = await stream.result()

if result.error:
    print(result.request_id, result.error.code, result.error.message)
else:
    print(result.stop_reason.value, result.usage, len(result.attempts))
```

`result()` 缓存同一次调用的结果。发生断流时，`result.text` 可能只有部分正文。用 `async with` 包裹提前结束的读取，确保关闭连接并释放并发名额。取消读取任务会向调用方继续抛出 `CancelledError`，流中缓存的结果标记为 `aborted`。模型选择错误会在创建流时同步抛出 `SelectionError`。旧的 `Provider.stream()` 只返回文本，失败、截断或需要工具时会抛出 `GatewayError`。

[错误分类和重试规则](docs/01-llm-gateway-design.md#8-统一错误重试与按模型限流)包含默认值和协议差异。运行 `.venv/bin/python -m unittest discover -s tests -p 'test_executor.py' -v` 可离线查看重试、超时、限流和取消的示例。

### 同一服务商按模型切换协议

在网页保持服务商为 DeepSeek，切换 Flash 和 Pro。[deepseek_provider](packages/llm-gateway/src/providers.py) 为每个模型声明一个 `api`，执行器用它查找适配器。两个模型共用服务地址和密钥。

| 模型 ID | `model.api` | 上游路径 | 提取正文的字段 |
| --- | --- | --- | --- |
| `deepseek-v4-flash` | `openai-completions` | `/chat/completions` | `choices[0].delta.content` |
| `deepseek-v4-pro` | `openai-responses` | `/responses` | `response.output_text.delta` 中的 `delta` |

在[离线测试](tests/test_provider_api.py)中给 `request = self.send.call_args.args[0]` 打断点，可以对照两次请求的地址、请求体和鉴权头。

```sh
.venv/bin/python -m unittest discover -s tests -k test_deepseek -v
```

### 聊天接口

`POST /chat` 接收去掉首尾空白后长度为 1 到 2000 个字符的 `message`，默认启用流式输出。可在终端直接观察 SSE 事件。

```sh
curl -N http://127.0.0.1:8000/chat \
  -H 'Content-Type: application/json' \
  -d '{"message":"用一句话解释流式输出"}'
```

流式请求先等待首个对外事件。**首个事件就是失败时，接口返回非 2xx JSON**，包含 `code`、`detail`、`request_id` 和可选的 `retry_after`（秒）。例如上游密钥无效会返回 HTTP 502 和 `upstream_auth_failed`。所有对话响应都带 `X-Request-ID`。

开始 SSE 后，每个事件占一行 `data: {"type":"delta","text":"…"}`，以空行分隔。按顺序拼接 `delta` 的 `text` 即可显示正文。普通回答以 `done` 结束。若 `done.stop_reason` 为 `length`，正文已截断。若为 `toolUse`，模型提出工具请求，当前对话不会执行工具。中途失败只发一次 `error`，保留已收到的文字。

设置 `"stream": false` 可一次获取 JSON 格式的 `reply`、`events`、`stop_reason` 和 `request_id`。失败时同样使用非 2xx 状态码，`reply` 可能是部分内容。

`GET /api/health` 检查本地服务状态并返回配置的模型名，不访问模型。

`GET /api/providers` 列出服务商、各自的模型 ID 和默认模型。目录来自本地配置，不检查密钥或账号权限。先从目录选择 `provider`，再选其中的 `model`。以下示例只切换模型，网页使用的默认配置保持不变。

```sh
curl http://127.0.0.1:8000/api/providers
curl -N http://127.0.0.1:8000/chat \
  -H 'Content-Type: application/json' \
  -d '{"provider":"deepseek","model":"deepseek-v4-pro","message":"你好"}'
```

省略 `provider` 时选择 DeepSeek，省略 `model` 时采用所选服务商的默认模型。DeepSeek 内置 `deepseek-v4-flash` 和 `deepseek-v4-pro`，OpenAI 内置 `gpt-5.4` 和 `gpt-6.1-sol`。配置自定义默认模型会将它加入对应目录，保留内置选项。未知服务商或模型组合在请求上游前返回 HTTP 400。客户端不能指定适配器、上游地址或密钥。

## 验证

```sh
npm --prefix apps/web test
npm --prefix apps/web run build
.venv/bin/python -m uv lock --check
.venv/bin/python -m pip check
.venv/bin/python -m unittest discover -s tests -v
```

自动化测试使用模拟上游，无需真实密钥。后续计划见[学习路线](docs/02-project-learning-roadmap.md)和[第一阶段清单](docs/03-phase-1-llm-gateway-scope.md)。
