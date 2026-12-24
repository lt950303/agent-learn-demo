# Agent Lab

一个用 Python 学习 Coding Agent 的项目。React + TypeScript 负责对话界面，Vite 负责开发和构建。FastAPI 调用 DeepSeek，并通过 SSE 把回复逐段发给浏览器。

## 本地开发

所有命令均在仓库根目录执行。先完成下方的[首次安装](#首次安装)。如果还没有 `apps/api/.env`，复制 [apps/api/.env.example](apps/api/.env.example) 为 `apps/api/.env`，填写 `DEEPSEEK_API_KEY`。该文件已被 Git 忽略。

后端启动时加载这个文件，通过 `os.getenv` 读取配置。已有环境变量优先。可选的 `DEEPSEEK_BASE_URL` 默认为 `https://api.deepseek.com`，无需追加 `/chat/completions`。`DEEPSEEK_MODEL` 默认为 `deepseek-flash`。修改配置后重启后端。

**终端一 · FastAPI**

```sh
.venv/bin/python -m uvicorn src.main:app --reload --reload-dir apps/api --reload-dir packages
```

**终端二 · Vite**

```sh
npm --prefix apps/web run dev
```

打开 [Agent Lab 开发页](http://127.0.0.1:5173/)。Vite 支持热更新，并把 `/chat` 和 `/api` 请求代理到 `127.0.0.1:8000`。

按 Enter 发送，Shift + Enter 换行。默认逐段显示回复，生成中可以停止，右上角「事件日志」可查看各个片段。每次只向 DeepSeek 发送本条消息，历史对话和日志保留在页面中，刷新或点击「新对话」即可清空。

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

工作区内的 Python 包均以可编辑方式安装。新增依赖时，修改所属成员的 `pyproject.toml`，运行 `.venv/bin/python -m uv lock`，再执行上面的导出和安装两条命令。将 `uv.lock` 与项目配置一起提交。

用 VS Code 打开仓库根目录时，Pylance 和 Pyright 通过 `typings/llm_gateway` 符号链接读取同一份网关源码。请保留这个链接，避免出现 `reportMissingImports`。

前端使用独立的 `package-lock.json`。建议用 Node.js 24 和 npm 安装依赖。

```sh
npm --prefix apps/web ci
```

## 代码入口

| 目录 | 职责 |
| --- | --- |
| [apps/web](apps/web/src/App.tsx) | React 对话界面、事件日志和 [SSE 客户端](apps/web/src/api.ts) |
| [apps/api](apps/api/src/main.py) | 组装 FastAPI 应用，注册接口并挂载已构建的页面 |
| [packages/llm-gateway](packages/llm-gateway/src/llm_gateway/deepseek.py) | 请求 DeepSeek Chat Completions，解析上游文本增量 |
| [tests](tests/) | 聊天接口、健康检查和静态页面测试 |

### 后端分层

后端源码位于 [apps/api/src](apps/api/src)。沿着一次对话请求可以依次阅读下面几个模块。

1. [api/router.py](apps/api/src/api/router.py) 注册路由，[api/chat.py](apps/api/src/api/chat.py) 处理 HTTP 请求，选择 JSON 或 SSE 响应。
2. [schemas/chat.py](apps/api/src/schemas/chat.py) 用 Pydantic 定义请求、单条事件和完整响应，校验字段与取值。
3. [services/chat.py](apps/api/src/services/chat.py) 将模型返回的文本转换为聊天事件。两种响应共用同一条事件流，完整回复只拼接 `delta` 事件的文本。

[core/config.py](apps/api/src/core/config.py) 集中管理应用名称、接口前缀和前端构建目录。[playground.py](apps/api/src/playground.py) 在 API 路由注册后挂载静态页面。

### 聊天接口

`POST /chat` 接收去掉首尾空白后长度为 1 到 2000 个字符的 `message`，默认启用流式输出。可在终端直接观察 SSE 事件。

```sh
curl -N http://127.0.0.1:8000/chat \
  -H 'Content-Type: application/json' \
  -d '{"message":"用一句话解释流式输出"}'
```

每个事件占一行 `data: {"type":"delta","text":"…"}`，以空行分隔。按顺序拼接 `delta` 的 `text` 即可显示正文。`done` 表示完成，配置错误或上游失败时以 `error` 结束。设置 `"stream": false` 可一次获取 JSON 格式的 `reply` 和 `events`。

`GET /api/health` 检查本地服务状态并返回配置的模型名，不访问模型。

## 验证

```sh
npm --prefix apps/web test
npm --prefix apps/web run build
.venv/bin/python -m uv lock --check
.venv/bin/python -m pip check
.venv/bin/python -m unittest discover -s tests -v
```

自动化测试使用模拟上游，无需真实密钥。后续计划见[学习路线](docs/02-project-learning-roadmap.md)和[第一阶段清单](docs/03-phase-1-llm-gateway-scope.md)。
