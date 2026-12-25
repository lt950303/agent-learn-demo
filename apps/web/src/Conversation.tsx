import { Fragment, useLayoutEffect, useRef } from 'react'
import type { Turn } from './useChat'

type DisplayEvent = Turn['events'][number]

function replyNotice(event?: DisplayEvent) {
  if (event?.type === 'error' || event?.type === 'cancel') return event.text
  if (event?.type !== 'done') return
  if (event.stop_reason === 'length') return '已达到输出长度上限，回复已截断。'
  if (event.stop_reason === 'toolUse') return '模型请求调用工具，当前对话未执行该工具。'
}

function Reply({ target, events }: Pick<Turn, 'target' | 'events'>) {
  const answer = events.filter(event => event.type === 'delta').map(event => event.text).join('')
  const notice = replyNotice(events.at(-1))

  return (
    <article>
      <strong>{target.name}</strong> <span className="reply-model">{target.model}</span>
      {events.length === 0 && <p className="notice">正在生成…</p>}
      {answer && <p className="answer">{answer}</p>}
      {notice && <p className="notice">{notice}</p>}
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
      {turns.map(({ prompt, target, events }, index) => (
        <Fragment key={index}>
          <div className="user">{prompt}</div>
          <Reply target={target} events={events} />
        </Fragment>
      ))}
    </div>
  )
}

const labels = {
  delta: '回复片段', done: '回复完成', error: '运行失败', cancel: '已停止',
  aborted: '已停止', length: '回复已截断', toolUse: '工具未执行',
}

function eventLabel(event: DisplayEvent) {
  const reason = event.type === 'done' || event.type === 'error' ? event.stop_reason : undefined
  return labels[reason ?? event.type]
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
        {turns.map(({ prompt, target, events }, index) => (
          <Fragment key={index}>
            <li>用户提问 · {target.name} / {target.model}<pre>{prompt}</pre></li>
            {events.map((event, eventIndex) => (
              <li key={eventIndex}>
                {eventLabel(event)} · {event.type}
                {event.text && <pre>{event.text}</pre>}
                {event.type === 'error' && <>
                  {event.code && <pre>错误码 · {event.code}</pre>}
                  {event.request_id && <pre>请求 ID · {event.request_id}</pre>}
                  {event.retry_after != null && <pre>建议等待 {event.retry_after} 秒后重试</pre>}
                </>}
              </li>
            ))}
          </Fragment>
        ))}
      </ol>
    </dialog>
  )
}
