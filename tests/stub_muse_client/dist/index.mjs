// A stand-in for muse-client 0.5.0. It talks to nobody: it plays $HOME/scene.json and notes
// in $HOME/heard.txt what it was asked. It was written after reading the real one, with none
// of its code, and does not prove that the real one behaves like this.
import { appendFileSync, existsSync, readFileSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'

const at = (name) => join(homedir(), name)
const read = (name) => existsSync(at(name)) && JSON.parse(readFileSync(at(name), 'utf8'))
const scene = () => read('scene.json') || {}
const chats = () => read('chats.json') || []
const note = (...row) => appendFileSync(at('heard.txt'), JSON.stringify(row) + '\n')
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const aborted = (signal) =>
  new Promise((resolve) => signal.addEventListener('abort', resolve, { once: true }))
const bare = (id) => (id ? id.replace(/^assistant-msg-/, '') : undefined)

export const assistantMessageId = bare
export class MuseError extends Error {
  name = 'MuseError'
}
export class MuseProtocolError extends MuseError {
  name = 'MuseProtocolError'
}
export class MuseHttpError extends MuseError {
  name = 'MuseHttpError'
  constructor(status, endpoint) {
    super(`Muse ${endpoint} returned HTTP ${status}`)
    Object.assign(this, { status, endpoint })
  }
}

/** A fault of the scene: a status, [status, endpoint], or the code of an error of the system. */
function play(fault, endpoint) {
  if (!fault) return
  if (typeof fault === 'number') throw new MuseHttpError(fault, endpoint)
  if (Array.isArray(fault)) throw new MuseHttpError(...fault)
  if (fault === 'TIMEOUT') throw new DOMException('mgst_made-up timed out', 'TimeoutError')
  if (fault.startsWith('Muse')) throw new MuseError(fault)
  // As fetch does. Nobody may see such a message: it could hold anything.
  const cause = Object.assign(new Error('mgst_made-up'), { code: fault })
  throw new TypeError('mgst_made-up failed', { cause })
}

let connects = 0
let sends = 0

export class MuseClient {
  static async connect(options) {
    const { connect = [], connect_ms: ms = 0, wake, wake_headers: headers = {} } = scene()
    if (!options.credentials) throw new Error('no credentials')
    note('CONNECT')
    await pause(ms)
    const wakeVM = async (id) => {
      note('WAKE', Date.now(), id)
      play(typeof wake === 'string' && wake)
      return { status: wake ?? 200, ok: !wake, headers: new Headers(headers) }
    }
    options.onVMSelected?.({ id: 'vm-1', name: '' }, { wakeVM })
    play(connect[Math.min(connects++, connect.length - 1)], '/v1/noise')
    note('CONNECTED')
    return new MuseClient()
  }

  async subscribe({ sessionId, signal }) {
    const known = chats().includes(sessionId)
    const { subscribe, subscribe_ms: ms = 0 } = scene()
    note('SUBSCRIBE', known)
    await Promise.race([pause(ms), aborted(signal)])
    if (signal.aborted) throw new MuseError('Muse request cancelled')
    play(subscribe, '/chat/subscribe')
    if (!known) throw new MuseHttpError(404, '/chat/subscribe')
    return { close() {}, [Symbol.asyncIterator]: () => this.#events(sessionId, signal) }
  }

  async *#events(sessionId, signal) {
    const { old = [], turns = [] } = scene()
    const event = ([, name, payload, raw]) => {
      const ids = { $OWN: this.own, $ALSO: this.also, $EARLIER: `own-${process.pid}-${sends - 1}` }
      const text = JSON.stringify(payload ?? {}).replace(/\$[A-Z]+/g, (name) => ids[name])
      const whole = { session_id: sessionId, ...JSON.parse(text) }
      return { type: 'event', event: name, payload: whole, raw: { ...raw } }
    }
    const cut = new Promise((resolve) => {
      this.cut = resolve
      signal.addEventListener('abort', resolve, { once: true })
    })
    for (const row of old) yield event(row)
    while (!this.own) await pause(5)
    for (const row of turns[Math.min(sends, turns.length) - 1] ?? []) {
      await Promise.race([pause(row[0]), cut])
      if (signal.aborted) throw new MuseError('Muse request cancelled')
      if (row[1] === 'LOST') throw new MuseError('Muse connection closed')
      if (row[1] === 'ENDED') return
      yield event(row)
    }
    await cut
    throw new MuseError('Muse request cancelled')
  }

  async sendMessage(text, { sessionId, signal }) {
    const { send, send_ms: ms = 0, elsewhere, two_ids: hasTwo } = scene()
    note('SEND', text, sessionId)
    await Promise.race([pause(ms), aborted(signal)])
    if (signal.aborted) throw new MuseError('Muse request cancelled')
    play(send, '/chat/stream')
    writeFileSync(at('chats.json'), JSON.stringify([...chats(), sessionId]))
    sends += 1
    this.own = `own-${process.pid}-${sends}`
    if (hasTwo) this.also = `also-${process.pid}-${sends}`
    const chat = { session_id: elsewhere ?? sessionId, is_thread: !elsewhere }
    const result = { message_id: this.own, reply_to_message_id: this.also, ...chat }
    return { messageId: this.own, replyToMessageId: this.also, raw: { result } }
  }

  close() {
    note('CLOSE')
    this.cut?.()
  }
}

const ENDS = ['completed', 'failed', 'errored', 'cancelled', 'canceled']
const DELTAS = ['delta.message_start', 'delta.text_append', 'delta.message_done']
const TEXTS = [...DELTAS, 'message.assistant']
const parentOf = (p) => p.reply_to_message_id ?? p.parent_message_id

/** What earlier turns have seen: 'task:<id>' and 'message:<id>'. */
export class ReplayScope {
  #ids = new Set()
  has(id) {
    return this.#ids.has(id.replace(':assistant-msg-', ':'))
  }
  retire(ids) {
    for (const id of ids) this.#ids.add(id.replace(':assistant-msg-', ':'))
  }
}

/** Only the rules that the plugin relies on, for a chat of its own. */
export class MuseTurn {
  replies = new Map()
  own = []
  taskFinished = false
  lastActivity = performance.now()
  #busy = false
  #tasks = new Set()
  #seen = new Set()

  constructor({ sessionId, ownsChat, replayScope }) {
    if (!ownsChat) throw new Error('the stand-in knows only chats of our own')
    Object.assign(this, { sessionId, replayScope })
  }

  acknowledge({ messageId, replyToMessageId, raw: { result } }) {
    if (result.session_id !== this.sessionId || result.is_thread !== true) {
      throw new MuseProtocolError('Muse did not acknowledge the dedicated side chat')
    }
    this.own = [messageId, replyToMessageId].filter(Boolean)
    return []
  }

  feed({ event, payload: p }) {
    const isStatus = /^(agent|task)\.status$/.test(event)
    if (p.session_id !== this.sessionId || !(isStatus || TEXTS.includes(event))) return []
    const messages = [p.message_id, p.id].filter(Boolean).map((id) => `message:${id}`)
    const ids = p.task_id ? [`task:${p.task_id}`, ...messages] : messages
    if (ids.some((id) => this.replayScope.has(id))) return []
    for (const id of ids) this.#seen.add(id)
    if (isStatus) this.#status(event, p)
    else this.#message(event, p)
    return []
  }

  #status(event, p) {
    const over = ENDS.includes(p.status)
    if (event === 'task.status') {
      // The end of a task that was not seen running says nothing.
      if (over && !this.own.includes(parentOf(p)) && !this.#tasks.has(p.task_id)) return
      if (p.status === 'running' && p.task_id) this.#tasks.add(p.task_id)
      if (over) this.#tasks.delete(p.task_id)
      this.taskFinished = over
    }
    const code = p.activity_code ?? p.status
    this.#busy = this.#tasks.size > 0 || !['', 'idle', 'online', ...ENDS].includes(code)
    this.taskFinished &&= this.#tasks.size === 0
    this.lastActivity = performance.now()
  }

  #message(event, p) {
    const keyOf = (id) => [...this.replies.keys()].find((key) => bare(key) === bare(id))
    const parent = parentOf(p)
    if (parent && !this.own.includes(parent) && !keyOf(parent)) return
    const key = keyOf(p.message_id) ?? p.message_id
    if (!this.replies.has(key) && this.replies.size === 32) {
      throw new MuseProtocolError('Too many messages for one turn')
    }
    const { text = '', done = false } = this.replies.get(key) ?? {}
    if (done && event !== 'message.assistant') return // Only the stored row changes it now.
    const whole = event === 'delta.message_done' || event === 'message.assistant'
    const now = whole ? (p.display_text ?? p.content ?? text) : text + (p.text ?? '')
    this.replies.set(key, { messageId: key, text: now, done: done || whole })
    this.lastActivity = performance.now()
  }

  completionDelay() {
    const all = [...this.replies.values()]
    if (this.#busy || all.some((reply) => !reply.done)) return Infinity
    const left = (ms) => Math.max(0, this.lastActivity + ms - performance.now())
    if (all.some((reply) => reply.text.trim())) return this.taskFinished ? 0 : left(3000)
    return this.taskFinished ? left(all.length ? 1000 : 3000) : Infinity
  }

  retire() {
    this.replayScope.retire([...this.#seen, ...this.own.map((id) => `message:${id}`)])
  }
}
