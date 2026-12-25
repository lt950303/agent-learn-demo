type ChatError = {
  type: 'error'
  text: string
  stop_reason?: 'error' | 'aborted'
  code?: string
  request_id?: string
  retry_after?: number
}

export type ChatEvent =
  | { type: 'delta'; text: string }
  | { type: 'done'; text: string; stop_reason?: 'length' | 'toolUse' }
  | ChatError

export type ProviderInfo = {
  id: string
  name: string
  default_model: string
  models: string[]
}

export type ModelSelection = { provider: string; model: string }

function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0
}

function isProviderInfo(value: unknown): value is ProviderInfo {
  if (!value || typeof value !== 'object') return false
  const { id, name, default_model, models } = value as Partial<ProviderInfo>
  return isNonEmptyString(id) && isNonEmptyString(name) && isNonEmptyString(default_model)
    && Array.isArray(models) && models.every(isNonEmptyString) && models.includes(default_model)
}

export async function listProviders(signal: AbortSignal): Promise<ProviderInfo[]> {
  const response = await fetch('/api/providers', { signal })
  if (!response.ok) throw new Error(`获取模型列表失败 (${response.status})`)
  const providers: unknown = await response.json()
  if (!Array.isArray(providers) || !providers.length || !providers.every(isProviderInfo)) {
    throw new Error('模型列表为空或格式异常')
  }
  return providers
}

export async function checkHealth(signal: AbortSignal): Promise<boolean> {
  try {
    const response = await fetch('/api/health', { signal })
    return response.ok && (await response.json()).status === 'ok'
  } catch {
    return false
  }
}

async function* readSse(response: Response): AsyncGenerator<ChatEvent> {
  if (!response.body) throw new Error('响应体为空')

  // 解码器负责跨块的 UTF-8 字符，pending 保留尚未收到空行的事件。
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let pending = ''
  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) return

      const frames = (pending + value).split(/\r?\n\r?\n/)
      pending = frames.pop() ?? ''
      for (const frame of frames) {
        const data = frame.split(/\r?\n/)
          .filter(line => line.startsWith('data:'))
          .map(line => line.slice(5))
          .join('\n')
        if (data) yield JSON.parse(data)
      }
    }
  } finally {
    await reader.cancel().catch(() => {})
  }
}

async function readChatFailure(response: Response): Promise<ChatEvent[]> {
  const body = await response.json().catch(() => null)
  // 非流式请求可能在生成部分正文后失败，按后端原有的事件顺序展示。
  if (Array.isArray(body?.events) && body.events.at(-1)?.type === 'error') return body.events

  const fallback = response.status === 400 ? '请检查服务商和模型选择。' : `对话请求失败（HTTP ${response.status}）。`
  const error: ChatError = { type: 'error', text: isNonEmptyString(body?.detail) ? body.detail : fallback }
  if (isNonEmptyString(body?.code)) error.code = body.code
  if (isNonEmptyString(body?.request_id)) error.request_id = body.request_id
  if (typeof body?.retry_after === 'number') error.retry_after = body.retry_after
  if (body?.stop_reason === 'error' || body?.stop_reason === 'aborted') error.stop_reason = body.stop_reason
  return [error]
}

export async function* requestChat(
  message: string,
  stream: boolean,
  signal: AbortSignal,
  selection?: ModelSelection,
): AsyncGenerator<ChatEvent> {
  const response = await fetch('/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ message, stream, provider: selection?.provider, model: selection?.model }),
    signal,
  })
  let events: AsyncGenerator<ChatEvent> | ChatEvent[]
  if (!response.ok) events = await readChatFailure(response)
  else if (stream) events = readSse(response)
  else events = (await response.json()).events

  for await (const event of events) {
    signal.throwIfAborted()
    yield event
    if (event.type === 'done' || event.type === 'error') return
  }
  throw new Error('响应缺少结束事件')
}
