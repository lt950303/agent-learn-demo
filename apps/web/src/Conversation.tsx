import { Fragment, useLayoutEffect, useRef } from 'react'
import type { Turn } from './useChat'

function Reply({ events }: Pick<Turn, 'events'>) {
  const tool = events.find(event => event.type === 'tool')
  const result = events.find(event => event.type === 'result')
  const answer = events.filter(event => event.type === 'delta').map(event => event.text).join('')
  const notice = events.find(event => event.type === 'error' || event.type === 'cancel')

  return (
    <article>
      <strong>Agent</strong>
      {tool && (result || !notice) && (
        <details>
          <summary>{result ? `已读取 ${tool.text} · 查看源码` : `正在读取 ${tool.text}`}</summary>
          {result && <pre>{result.text}</pre>}
        </details>
      )}
      <p className="answer">{answer}{notice?.text}</p>
    </article>
  )
}

export function Messages({ turns }: { turns: Turn[] }) {
  const list = useRef<HTMLDivElement>(null)
  const follow = useRef(true)

  useLayoutEffect(() => {
    follow.current = true
  }, [turns.length])

  useLayoutEffect(() => {
    const node = list.current
    if (node && follow.current) node.scrollTop = node.scrollHeight
  }, [turns])

  return (
    <div
      id="messages" ref={list} role="log" aria-label="对话内容"
      onScroll={({ currentTarget: node }) => {
        follow.current = node.scrollHeight - node.clientHeight - node.scrollTop < 60
      }}
    >
      {turns.map(({ prompt, events }, index) => (
        <Fragment key={index}>
          <div className="user">{prompt}</div>
          <Reply events={events} />
        </Fragment>
      ))}
    </div>
  )
}

const labels = {
  tool: '调用工具', result: '工具返回', delta: '回复片段',
  done: '回复完成', error: '运行失败', cancel: '已停止',
}

export function EventLog({ turns, onClose }: { turns: Turn[]; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const list = useRef<HTMLOListElement>(null)

  useLayoutEffect(() => {
    dialog.current?.showModal()
    if (list.current) list.current.scrollTop = list.current.scrollHeight
  }, [])

  return (
    <dialog ref={dialog} aria-labelledby="log-title" onClose={onClose}>
      <div className="dialog-heading">
        <h2 id="log-title">事件日志</h2>
        <button id="close" aria-label="关闭" onClick={() => dialog.current?.close()}>
          <svg viewBox="0 0 24 24"><path d="m6 6 12 12M6 18 18 6" /></svg>
        </button>
      </div>
      <ol id="events" ref={list}>
        {turns.map(({ prompt, events }, index) => (
          <Fragment key={index}>
            <li>用户提问 · prompt<pre>{prompt}</pre></li>
            {events.map(({ type, text }, eventIndex) => (
              <li key={eventIndex}>
                {labels[type]} · {type}
                {text && <pre>{text}</pre>}
              </li>
            ))}
          </Fragment>
        ))}
      </ol>
    </dialog>
  )
}
