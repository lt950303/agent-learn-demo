export type ChatEvent = {
  type: 'tool' | 'result' | 'delta' | 'done' | 'error'
  text: string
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

export async function* requestChat(
  prompt: string,
  stream: boolean,
  signal: AbortSignal,
): AsyncGenerator<ChatEvent> {
  const response = await fetch('/api/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ prompt, stream }),
    signal,
  })
  if (!response.ok) throw new Error(`对话请求失败 (${response.status})`)

  const events: AsyncGenerator<ChatEvent> | ChatEvent[] = stream
    ? readSse(response)
    : (await response.json()).events

  for await (const event of events) {
    signal.throwIfAborted()
    yield event
    if (event.type === 'done' || event.type === 'error') return
  }
  throw new Error('响应缺少结束事件')
}
