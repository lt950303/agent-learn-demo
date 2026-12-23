# Agent Lab

一个用 Python 学习 Coding Agent 的项目。React + TypeScript 负责对话界面，Vite 负责开发和构建，FastAPI 提供 HTTP 接口。演示使用离线模拟模型，无需 API Key 或数据库。

## 本地开发

所有命令均在仓库根目录执行。先完成下方的[首次安装](#首次安装)，再用两个终端分别运行后端和前端。

**终端一 · FastAPI**

```sh
.venv/bin/python -m uvicorn src.main:app --reload --reload-dir apps/api --reload-dir packages
```

**终端二 · Vite**

```sh
npm --prefix apps/web run dev
```

打开 [Agent Lab 开发页](http://127.0.0.1:5173/)。Vite 支持热更新，并把 `/api` 请求代理到 `127.0.0.1:8000`。

点击「解读代码」，展开「查看源码」可以看到实际读取的 [hello.py](hello.py)。点击右上角「事件日志」可以逐条查看工具请求、工具结果和回复片段。切换「流式输出」可以比较逐段展示与一次返回的效果。输入框支持 Enter 发送、Shift + Enter 换行。

演示按关键词选择固定回复，只能解读指定示例、分两段输出「已退款」和介绍 Agent。工具只允许读取根目录的 `hello.py`，不会执行脚本。对话与事件日志仅在当前页面保留，每次请求独立处理，刷新或点击「新对话」即可清空。

### 模型密钥与请求地址（可选）

如果还没有 `apps/api/.env`，将 [apps/api/.env.example](apps/api/.env.example) 复制为 `apps/api/.env`。只在本地文件中填写 `OPENAI_API_KEY` 或 `DEEPSEEK_API_KEY`。Git 已忽略该文件。

`OPENAI_BASE_URL` 和 `DEEPSEEK_BASE_URL` 预填了官方基础地址。使用自建网关时，替换对应的基础地址即可，无需追加 `/responses` 或 `/chat/completions`。当前离线演示不会读取这些配置或调用真实模型。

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

四个 Python 成员都以可编辑方式安装。新增依赖时，修改所属成员的 `pyproject.toml`，运行 `.venv/bin/python -m uv lock`，再执行上面的导出和安装两条命令。将 `uv.lock` 与项目配置一起提交。

前端使用独立的 `package-lock.json`。建议用 Node.js 24 和 npm 安装依赖。

```sh
npm --prefix apps/web ci
```

## 代码入口

| 目录 | 职责 |
| --- | --- |
| [apps/web](apps/web/src/App.tsx) | React 对话界面、事件日志和 [SSE 客户端](apps/web/src/api.ts) |
| [apps/api](apps/api/src/main.py) | 组装 FastAPI 应用，注册接口并挂载已构建的页面 |
| [packages/agent-core](packages/agent-core/src/agent_core/__init__.py) | 消费模型事件，按需调用注入的只读工具，将结果交给下一次模型调用 |
| [packages/llm-gateway](packages/llm-gateway/src/llm_gateway/__init__.py) | 用异步生成器模拟单次模型调用 |
| [packages/agent-tools](packages/agent-tools/src/agent_tools/__init__.py) | 限制读取的文件和内容大小 |
| [tests](tests/) | 模型、工具调用流程和 Web 接口测试 |

### 后端分层

后端源码位于 [apps/api/src](apps/api/src)。沿着一次对话请求可以依次阅读下面几个模块。

1. [api/router.py](apps/api/src/api/router.py) 注册路由，[api/chat.py](apps/api/src/api/chat.py) 处理 HTTP 请求，选择 JSON 或 SSE 响应。
2. [schemas/chat.py](apps/api/src/schemas/chat.py) 用 Pydantic 定义请求、单条事件和完整响应，校验字段与取值。
3. [services/chat.py](apps/api/src/services/chat.py) 调用 `agent_core` 并注入只读工具。两种响应共用同一条事件流，完整回复只拼接 `delta` 事件的文本。

[core/config.py](apps/api/src/core/config.py) 集中管理应用名称、接口前缀和前端构建目录。[playground.py](apps/api/src/playground.py) 在 API 路由注册后挂载静态页面。

### 演示接口

`GET /api/health` 检查服务状态。`POST /api/chat` 接收以下 JSON 请求。

```json
{"prompt": "解释一下 hello.py 做了什么", "stream": true}
```

默认通过 SSE 依次发送 `tool`、`result`、`delta` 和 `done` 事件。直接回答时跳过工具事件，失败时以 `error` 结束。设置 `stream` 为 `false` 可一次获取 `reply` 和 `events`。这是演示接口，正式网关的协议和验收范围见[第一阶段清单](docs/03-phase-1-llm-gateway-scope.md)。

## 验证

```sh
npm --prefix apps/web test
npm --prefix apps/web run build
.venv/bin/python -m uv lock --check
.venv/bin/python -m pip check
.venv/bin/python -m unittest discover -s tests -v
```

后续按[学习路线](docs/02-project-learning-roadmap.md)逐步替换模拟实现。当前示例用于观察调用过程，未接入真实模型或持久化会话。
