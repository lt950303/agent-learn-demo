import { useLayoutEffect, useRef, useState } from 'react'
import { EventLog, Messages } from './Conversation'
import { useChat } from './useChat'
import agent from './assets/agent.svg'
import logo from './assets/logo.svg'

const examples = [
  {
    title: '编写代码', prompt: '用 Python 写一个倒计时', color: 'purple',
    path: 'm7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16',
  },
  {
    title: '流式回复', prompt: '流式输出是怎么实现的？', color: 'blue',
    path: 'M3 10v4m4.5-8v12M12 3v18m4.5-13v8M21 10v4',
  },
  {
    title: '认识 Agent', prompt: '举例说明什么是 AI Agent', color: 'orange',
    path: 'M10 3c1.3 6 3 7.8 9 9-6 1.2-7.7 3-9 9-1.3-6-3-7.8-9-9 6-1.2 7.7-3 9-9ZM19 2v6m-3-3h6m-2 12v4m-2-2h4',
  },
]

export default function App() {
  const { turns, online, running, ask, stop, reset } = useChat()
  const [draft, setDraft] = useState('')
  const [stream, setStream] = useState(true)
  const [showLog, setShowLog] = useState(false)
  const input = useRef<HTMLTextAreaElement>(null)
  const chatting = turns.length > 0

  useLayoutEffect(() => {
    const node = input.current!
    node.style.height = 'auto'
    node.style.height = node.scrollHeight + 'px'
  }, [draft])

  function send(prompt: string) {
    if (running || !prompt.trim()) return
    setDraft('')
    ask(prompt.trim(), stream)
  }

  function newChat() {
    reset()
    setDraft('')
    input.current?.focus()
  }

  return (
    <div className={chatting ? 'playground chatting' : 'playground'}>
      <header>
        <div className="brand"><img width="35" height="35" src={logo} alt="" />Agent Lab</div>
        <nav aria-label="对话工具">
          <span id="status" role="status" className={online ? 'online' : ''}>
            {online === null ? '连接中' : online ? '本地服务在线' : '连接中断'}
          </span>
          <button aria-haspopup="dialog" onClick={() => setShowLog(true)}>
            <svg viewBox="0 0 24 24"><path d="M3 12h4l3-9 4 18 3-9h4" /></svg>事件日志
          </button>
          <button id="reset" onClick={newChat}>
            <svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14" /></svg>新对话
          </button>
        </nav>
      </header>

      <main>
        {chatting ? <Messages turns={turns} /> : (
          <section id="welcome">
            <img src={agent} alt="" width="216" height="139" />
            <h1>你好，我是 <span>DeepSeek</span></h1>
            <p>我可以帮你写代码、解释概念、梳理思路。</p>
          </section>
        )}

        <form id="composer" onSubmit={event => {
          event.preventDefault()
          if (running) stop()
          else send(draft)
        }}>
          <textarea
            ref={input} rows={2} aria-label="输入问题" maxLength={2000}
            placeholder={chatting ? '输入问题…' : '输入问题，或选择下方示例…'}
            value={draft} onChange={event => setDraft(event.target.value)}
            onKeyDown={event => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && !running) {
                event.preventDefault()
                send(draft)
              }
            }}
          />
          <div className="toolbar">
            <span className="model">
              <svg viewBox="0 0 24 24">
                <rect x="5" y="5" width="14" height="14" rx="3" />
                <path d="M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3" />
                <rect x="9" y="9" width="6" height="6" rx="1" />
              </svg>
              DeepSeek
            </span>
            <label>
              <input
                type="checkbox" role="switch" checked={stream} disabled={running}
                onChange={event => setStream(event.target.checked)}
              />
              流式输出
            </label>
            <button
              id="send" type="submit" disabled={!running && !draft.trim()} className={running ? 'stop' : ''}
              aria-label={running ? '停止生成' : '发送'} title={running ? '停止生成' : '发送 (Enter)'}
            >
              <svg viewBox="0 0 24 24"><path d="M12 20V4m-7 7 7-7 7 7" /></svg>
            </button>
          </div>
        </form>

        {!chatting && (
          <section id="examples" aria-label="示例问题">
            {examples.map(({ title, prompt, color, path }) => (
              <button key={title} onClick={() => send(prompt)}>
                <span className={`icon ${color}`}><svg viewBox="0 0 24 24"><path d={path} /></svg></span>
                <strong>{title}</strong>
                <span className="question">{prompt}</span>
              </button>
            ))}
          </section>
        )}
      </main>

      <footer>
        <svg viewBox="0 0 24 24"><path d="M12 2 4 5v6c0 5 3.5 9 8 11 4.5-2 8-6 8-11V5ZM9 12l2 2 4-4" /></svg>
        每次只向 DeepSeek 发送当前消息
      </footer>
      {showLog && <EventLog turns={turns} onClose={() => setShowLog(false)} />}
    </div>
  )
}
