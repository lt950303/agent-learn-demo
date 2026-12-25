import assert from 'node:assert/strict'
import test from 'node:test'
import { checkHealth, listProviders, requestChat } from '../src/api.ts'

const delta = { type: 'delta', text: '已' }
const done = { type: 'done', text: '' }
const frame = event => `data: ${JSON.stringify(event)}\n\n`

const provider = { id: 'custom', name: '自定义', default_model: 'b', models: ['a', 'b'] }

test('保留服务商目录中的自定义模型和默认模型', async t => {
  const { signal } = new AbortController()
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/api/providers')
    assert.equal(options.signal, signal)
    return Response.json([provider])
  })
  assert.deepEqual(await listProviders(signal), [provider])
})

test('目录请求失败、为空或默认模型不可用时拒绝加载', async t => {
  const { signal } = new AbortController()
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response(null, { status: 503 }))
  await assert.rejects(listProviders(signal), /503/)
  for (const data of [null, [], [null], [{ ...provider, models: ['a'] }], [{ ...provider, models: ['b', 1] }]]) {
    fetch.mock.mockImplementation(async () => Response.json(data))
    await assert.rejects(listProviders(signal), /模型列表/)
  }
})

test('切换模型后，流式和非流式请求分别携带所选服务商及模型 ID', async t => {
  const { signal } = new AbortController()
  const fetch = t.mock.method(globalThis, 'fetch', async (_, options) =>
    JSON.parse(options.body).stream ? new Response(frame(done)) : Response.json({ events: [done] }),
  )
  const first = { provider: 'deepseek', model: 'deepseek-v4-pro' }
  const second = { provider: 'custom', model: 'b' }
  for (const [stream, choice] of [[true, first], [false, second]]) {
    const events = requestChat('你好', stream, signal, { ...choice, name: '仅展示' })
    assert.deepEqual(await Array.fromAsync(events), [done])
    const [url, options] = fetch.mock.calls.at(-1).arguments
    assert.equal(url, '/chat')
    assert.deepEqual(JSON.parse(options.body), { message: '你好', stream, ...choice })
  }
})

test('模型不可用时返回后端错误提示，不误报连接中断', async t => {
  const detail = '该服务商未注册该模型。'
  t.mock.method(globalThis, 'fetch', async () => Response.json({ detail }, { status: 400 }))
  const { signal } = new AbortController()
  const events = requestChat('你好', true, signal, { provider: 'custom', model: 'missing' })
  assert.deepEqual(await Array.fromAsync(events), [{ type: 'error', text: detail }])
})

test('首个片段前的 HTTP 错误保留错误码、请求 ID 和重试时间', async t => {
  const detail = '模型请求过于频繁，请稍后重试。'
  const metadata = { code: 'upstream_rate_limited', request_id: 'req-1', retry_after: 3 }
  t.mock.method(globalThis, 'fetch', async () => Response.json({ detail, ...metadata }, { status: 429 }))
  const events = requestChat('测试', true, new AbortController().signal)
  assert.deepEqual(await Array.fromAsync(events), [{ type: 'error', text: detail, ...metadata }])
})

test('流式和非流式中途失败都保留已收到的正文和错误事件，不重复显示', async t => {
  const error = {
    type: 'error', text: '模型服务连接中断。', stop_reason: 'error',
    code: 'stream_interrupted', request_id: 'req-2',
  }
  t.mock.method(globalThis, 'fetch', async (_, options) =>
    JSON.parse(options.body).stream
      ? new Response(frame(delta) + frame(error))
      : Response.json({
          reply: delta.text, events: [delta, error], code: error.code, detail: error.text, request_id: error.request_id,
        }, { status: 502 }),
  )
  for (const stream of [true, false]) {
    const events = requestChat('测试', stream, new AbortController().signal)
    assert.deepEqual(await Array.fromAsync(events), [delta, error])
  }
})

test('HTTP 错误响应不符合约定时只提示状态码，不暴露原始内容', async t => {
  t.mock.method(globalThis, 'fetch', async () => new Response('<html>proxy error</html>', { status: 503 }))
  const events = requestChat('测试', false, new AbortController().signal)
  assert.deepEqual(await Array.fromAsync(events), [{ type: 'error', text: '对话请求失败（HTTP 503）。' }])
})

test('保留截断、工具调用和服务端取消的终止原因', async t => {
  const fetch = t.mock.method(globalThis, 'fetch')
  for (const terminal of [
    { ...done, stop_reason: 'length' },
    { ...done, stop_reason: 'toolUse' },
    { type: 'error', text: '已取消。', stop_reason: 'aborted' },
  ]) {
    fetch.mock.mockImplementation(async () => new Response(frame(delta) + frame(terminal)))
    const events = requestChat('测试', true, new AbortController().signal)
    assert.deepEqual(await Array.fromAsync(events), [delta, terminal])
  }
})

test('SSE 在连接关闭前返回首段，支持中文拆包、粘包和 CRLF', async t => {
  const { readable, writable } = new TransformStream()
  const writer = writable.getWriter()
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response(readable))
  const { signal } = new AbortController()
  const stream = requestChat('分段回复', true, signal)
  const first = stream.next()
  const bytes = Buffer.from(frame(delta))
  const split = bytes.indexOf('已') + 1
  await writer.write(bytes.subarray(0, split))
  await writer.write(bytes.subarray(split))
  assert.deepEqual((await first).value, delta)
  const [url, options] = fetch.mock.calls[0].arguments
  assert.equal(url, '/chat')
  assert.equal(options.method, 'POST')
  assert.deepEqual(JSON.parse(options.body), { message: '分段回复', stream: true })
  assert.equal(options.signal, signal)

  const remaining = Array.fromAsync(stream)
  const next = { type: 'delta', text: '退款' }
  await writer.write(Buffer.from((frame(next) + frame(done)).replaceAll('\n', '\r\n')))
  assert.deepEqual(await remaining, [next, done])
})

test('非流式请求发送相同的 JSON 参数，按顺序返回事件', async t => {
  const { signal } = new AbortController()
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/chat')
    assert.equal(options.method, 'POST')
    assert.deepEqual(JSON.parse(options.body), { message: '测试', stream: false })
    assert.equal(options.signal, signal)
    return Response.json({ reply: '已', events: [delta, done] })
  })
  assert.deepEqual(await Array.fromAsync(requestChat('测试', false, signal)), [delta, done])
})

test('取消后不再返回已缓冲的事件', async t => {
  t.mock.method(globalThis, 'fetch', async () => new Response(frame(delta) + frame(done)))
  const controller = new AbortController()
  const stream = requestChat('测试', true, controller.signal)
  assert.deepEqual((await stream.next()).value, delta)
  controller.abort()
  await assert.rejects(stream.next(), { name: 'AbortError' })
})

test('缺少终态时拒绝将部分内容当作完整回复', async t => {
  t.mock.method(globalThis, 'fetch', async () => new Response(frame(delta)))
  const stream = requestChat('测试', true, new AbortController().signal)
  await assert.rejects(Array.fromAsync(stream), /缺少结束事件/)
})

test('DeepSeek 中途失败时保留已收到的回复，以 error 结束', async t => {
  const error = { type: 'error', text: 'DeepSeek 连接中断' }
  t.mock.method(globalThis, 'fetch', async () => new Response(frame(delta) + frame(error)))
  const stream = requestChat('测试', true, new AbortController().signal)
  assert.deepEqual(await Array.fromAsync(stream), [delta, error])
})

test('健康检查区分可用和离线状态', async t => {
  const { signal } = new AbortController()
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json({ status: 'ok' }))
  assert.equal(await checkHealth(signal), true)
  fetch.mock.mockImplementation(async () => { throw new TypeError('Network error') })
  assert.equal(await checkHealth(signal), false)
})
