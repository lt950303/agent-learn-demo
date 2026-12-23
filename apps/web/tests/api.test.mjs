import assert from 'node:assert/strict'
import test from 'node:test'
import { checkHealth, requestChat } from '../src/api.ts'

const delta = { type: 'delta', text: '已' }
const done = { type: 'done', text: '' }
const frame = event => `data: ${JSON.stringify(event)}\n\n`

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
