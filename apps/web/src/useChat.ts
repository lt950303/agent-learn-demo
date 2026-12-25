import { useEffect, useRef, useState } from 'react'
import { checkHealth, requestChat, type ChatEvent, type ModelSelection } from './api'

type DisplayEvent = ChatEvent | { type: 'cancel'; text: string }
export type ChatModel = ModelSelection & { name: string }
export type Turn = { prompt: string; target: ChatModel; events: DisplayEvent[] }

export function useChat() {
  const [turns, setTurns] = useState<Turn[]>([])
  const [running, setRunning] = useState(false)
  const [online, setOnline] = useState<boolean | null>(null)
  const current = useRef<AbortController | null>(null)

  useEffect(() => {
    let health: AbortController
    async function updateHealth() {
      health?.abort()
      const request = new AbortController()
      health = request
      const ok = await checkHealth(request.signal)
      if (!request.signal.aborted) setOnline(ok)
    }

    updateHealth()
    window.addEventListener('focus', updateHealth)
    return () => {
      window.removeEventListener('focus', updateHealth)
      health.abort()
      current.current?.abort()
      current.current = null
    }
  }, [])

  async function ask(prompt: string, stream: boolean, target: ChatModel) {
    if (!prompt || current.current) return
    const request = new AbortController()
    current.current = request
    setRunning(true)
    setTurns([...turns, { prompt, target, events: [] }])

    // A reset can start another request while the previous reader is closing.
    let events: DisplayEvent[] = []
    function record(event: DisplayEvent) {
      events = [...events, event]
      setTurns([...turns, { prompt, target, events }])
    }

    try {
      for await (const event of requestChat(prompt, stream, request.signal, target)) {
        if (current.current !== request) return
        setOnline(true)
        record(event)
      }
    } catch {
      if (current.current !== request) return
      if (request.signal.aborted) {
        record({ type: 'cancel', text: '已停止生成。' })
      } else {
        record({ type: 'error', text: '连接中断，请检查本地服务后重试。' })
        setOnline(false)
      }
    } finally {
      if (current.current === request) {
        current.current = null
        setRunning(false)
      }
    }
  }

  function stop() {
    current.current?.abort()
  }

  function reset() {
    stop()
    current.current = null
    setRunning(false)
    setTurns([])
  }

  return { turns, running, online, ask, stop, reset }
}
