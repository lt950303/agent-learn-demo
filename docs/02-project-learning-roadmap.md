# Python 简化版 pi 学习路线

[LLM Gateway 设计方案](./01-llm-gateway-design.md) · [第一阶段功能范围与验收](./03-phase-1-llm-gateway-scope.md)

**最终目标**是用 Python 做出一个能在本地项目中工作的简化版 Coding Agent。它能理解任务、主动读取文件、根据结果继续推理、在授权范围内修改文件并验证，还能在下次启动后继续上次的工作。

学习时始终追问三个问题。下一步由谁决定？这一步拿到了哪些信息？出错后哪些操作可以安全地再做一次？

## 一、用同一个任务串起六个阶段

从一个小问题开始练习。用户问“这个项目的 `hello.py` 做了什么？请根据文件内容回答。”每学完一层，就让系统多承担一件原本要人手动完成的事。

| 阶段 | 要学会的能力 | 同一个任务能做到哪一步 |
| --- | --- | --- |
| 1 · LLM Gateway | 统一一次模型调用 | 把文件内容贴给模型，能流式或一次性得到解释。也能接收模型提出的读文件请求 |
| 2 · Tool System | 将工具描述与实际执行连接起来 | 给定一次读文件请求，能检查参数、读取指定文件并返回带调用 ID 的结果 |
| 3 · Agent Loop | 让模型根据工具结果决定下一步 | 只给文件名，Agent 自己完成“请求读取、执行、再次询问模型、回答” |
| 4 · Session | 保存并恢复任务历史 | 关闭程序后再问“刚才读的是哪个文件”，能从上次会话继续 |
| 5 · Context Engineering | 在有限的上下文窗口内保留关键信息 | 经过多轮讨论和长文件输出，仍能说清原任务、已读文件和未解决的问题 |
| 6 · Coding Agent | 组合工具、权限、会话和验证 | 在练习项目中按要求调整提示文字，验证改动，报告结果和未验证的部分 |

## 二、先认识 pi 的三层分工

本地参考目录为 `/Users/leiting/code-repo/pi-main`。以下链接指向这份源码。优先追踪一次请求经过的函数，遇到具体问题再看周边模块。

| pi 源码 | 主要责任 | 本项目重点借鉴 |
| --- | --- | --- |
| [packages/ai](/Users/leiting/code-repo/pi-main/packages/ai/src/models.ts#L967) | 处理模型、鉴权、协议、事件与结果 | 一次模型调用如何被统一 |
| [packages/agent](/Users/leiting/code-repo/pi-main/packages/agent/src/agent-loop.ts#L172) | 消费模型结果，执行工具，管理循环 | 谁决定继续、停止和取消 |
| [packages/coding-agent](/Users/leiting/code-repo/pi-main/packages/coding-agent/src/core/sdk.ts#L396) | 组装模型、工具、会话、项目环境 | 如何把通用 Agent 变成能在仓库里工作的应用 |

Python 项目先把 Gateway 做成可在进程内调用的异步库，再为它加 HTTP 入口。Agent 只依赖注入的模型调用能力。这样，学习 Agent Loop 时可以直接换成模拟模型，也可以选择真实模型，无需为每次实验启动 HTTP 服务。

## 三、各阶段怎么学

### 阶段 1 · LLM Gateway

**核心问题**是模型换了、协议换了，Agent 还需要改哪些地方？

1. 从消息和内容块开始，区分一条助手消息、一段增量文字和一次工具调用。
2. 用固定回复的模拟模型跑通统一事件流，让流式展示与完整结果共用一次调用。
3. 接入 OpenAI、DeepSeek，加入结构化输出、提示词版本、可观测性和错误处理，最后接入两种 HTTP 协议。

**验收**　同一份模拟回复用两种消费方式读取，正文、调用 ID、结束原因和分类用量一致。换成真实模型时，调用方沿用同一套接口。具体进度以[第一阶段清单](./03-phase-1-llm-gateway-scope.md)为准。

**源码阅读**　[消息与内容块](/Users/leiting/code-repo/pi-main/packages/ai/src/types.ts#L583) · [流式与完整调用](/Users/leiting/code-repo/pi-main/packages/ai/src/models.ts#L967) · [模拟 Provider](/Users/leiting/code-repo/pi-main/packages/ai/src/providers/faux.ts#L713)

### 阶段 2 · Tool System

**核心问题**是模型说“读取文件”后，谁来判断这次调用是否合法？

先实现一个只读工具。工具声明包含名称、用途和参数约束，执行端还要知道工作目录、可访问范围、输出上限和取消信号。先通过固定的工具调用单独验证执行端，再接入模型。错误也要形成可关联的工具结果，让下一轮模型知道失败原因。

**验收**　正常文件能读，越界路径、错误参数和不存在的文件都得到可解释的失败。长文件有截断提示。两次同名工具调用即使返回顺序不同，也能通过调用 ID 各自匹配。

**源码阅读**　[工具声明](/Users/leiting/code-repo/pi-main/packages/ai/src/types.ts#L804) · [可执行工具](/Users/leiting/code-repo/pi-main/packages/agent/src/types.ts#L485) · [参数检查](/Users/leiting/code-repo/pi-main/packages/agent/src/agent-loop.ts#L708) · [读取文件](/Users/leiting/code-repo/pi-main/packages/coding-agent/src/core/tools/read.ts#L232)

### 阶段 3 · Agent Loop

**核心问题**是一次用户任务为何可能需要多次成功的模型调用？

先用模拟模型预设两轮回复。第一轮请求读文件，循环保存助手消息、调用工具、追加工具结果。第二轮模型看见结果后给出解释。先做串行执行，再学习并行工具、取消、最大轮次与总预算。模型出错、取消或输出截断时，禁止执行该条消息中的工具。

**验收**　普通问题调用模型一次。读文件问题调用模型两次、执行工具一次。模型反复请求工具时会触发轮次上限。模拟上游临时失败并重试，已完成的读文件操作不会被重新执行。

**源码阅读**　[注入模型调用](/Users/leiting/code-repo/pi-main/packages/agent/src/stream-fn.ts#L5) · [消费单轮事件](/Users/leiting/code-repo/pi-main/packages/agent/src/agent-loop.ts#L390) · [决定下一轮](/Users/leiting/code-repo/pi-main/packages/agent/src/agent-loop.ts#L250)

### 阶段 4 · Session

**核心问题**是程序退出后，要保存什么，才能恢复一次任务？

先按顺序追加保存用户消息、助手消息、工具请求与结果、模型选择。恢复时从记录重建有效历史。先支持线性历史，再参考 pi 的父子条目关系学习分支。

如果上次退出时有工具请求但没有结果，先查证执行状态。能找回结果就按原调用 ID 补齐。无法确认时，保留原始记录并补入同一 ID 的中断说明，明确执行结果未知，避免直接重做有副作用的操作。补齐后再向模型提交历史。

**验收**　重启后能继续追问，历史中的工具结果仍关联原调用。恢复会话不需要重新访问模型或重新执行工具。切换分支后，另一条分支的消息不会混入本次请求。

**源码阅读**　[会话存储](/Users/leiting/code-repo/pi-main/packages/coding-agent/src/core/session-manager.ts#L988) · [追加消息](/Users/leiting/code-repo/pi-main/packages/coding-agent/src/core/session-manager.ts#L1247) · [恢复上下文](/Users/leiting/code-repo/pi-main/packages/coding-agent/src/core/session-manager.ts#L579)

### 阶段 5 · Context Engineering

**核心问题**是完整历史很长时，下一次模型调用真正需要看见什么？

先区分永久保存的会话记录和本次送给模型的消息。根据模型窗口、预留输出和历史用量估算预算。优先限制大段工具输出，保留当前目标、最新约束、必要证据和最近几轮，再将早期历史压缩为摘要。切分时保持工具调用与结果成对出现。

**验收**　用一个很小的上下文预算强制触发压缩。能对照压缩前后的模型输入，说明哪些内容被保留、哪些被摘要、哪些只存放在会话里。摘要失败时仍能从原历史恢复。

**源码阅读**　[筛选模型可见消息](/Users/leiting/code-repo/pi-main/packages/coding-agent/src/core/messages.ts#L157) · [估算用量](/Users/leiting/code-repo/pi-main/packages/coding-agent/src/core/compaction/compaction.ts#L196) · [选择压缩边界](/Users/leiting/code-repo/pi-main/packages/coding-agent/src/core/compaction/compaction.ts#L448)

### 阶段 6 · Coding Agent

**核心问题**是怎样让通用循环在真实工作目录里完成可验证的任务？

从 `apps/web` 的对话界面开始，组装前五阶段的能力。先开放查找和读取，再在授权的练习目录内加入编辑、写入与受控命令执行。把工作目录、项目约束和可用工具交给模型，将权限检查、超时和输出限制放在执行端。

**验收**　给定一个有明确预期的练习任务，Agent 能定位文件、说明改动、执行授权范围内的修改、查看差异并核验结果。故意让验证失败时，它能展示失败证据，说明剩余问题。重启后还能接着处理。

**源码阅读**　[只读与编码工具集](/Users/leiting/code-repo/pi-main/packages/coding-agent/src/core/tools/index.ts#L195) · [系统提示词](/Users/leiting/code-repo/pi-main/packages/coding-agent/src/core/system-prompt.ts#L146) · [应用组装](/Users/leiting/code-repo/pi-main/packages/coding-agent/src/core/sdk.ts#L396)

## 四、如何判断自己学会了

每完成一阶段，用刚才的文件问答任务做一次复盘。

- **画出调用过程。** 标出用户输入、模型请求、工具执行和最终回答的先后顺序。
- **替换一个组件。** 例如把真实模型换成模拟模型，观察上层能否保持原样。
- **制造一次失败。** 例如断流、工具参数错误或摘要失败，说明谁发现问题、谁收尾、哪些状态可以恢复。

当前从[第一阶段的第一步](./03-phase-1-llm-gateway-scope.md#11-消息和内容块)开始。先能准确描述一条带工具请求的助手消息，再学习它如何通过流式事件逐步生成。
