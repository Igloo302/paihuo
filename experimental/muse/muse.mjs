// The Muse side of muse:gadget: one side chat of its own in Muse, over muse-client.
import { X509Certificate, createHash, randomUUID } from 'node:crypto'
import { existsSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'
import { setTimeout as sleep } from 'node:timers/promises'
import tls from 'node:tls'
import { fileURLToPath } from 'node:url'

const FOLDER = dirname(fileURLToPath(import.meta.url))
// Not muse-client's default on Linux: that is the folder of the official SDK, whose ids differ.
export const PAIRING = join(homedir(), 'Library', 'Application Support', 'MuseGadgetPair')
const WAKE_MS = 120_000 // How long a sleeping Muse may take.
const WAKE_GAP_MS = 30_000 // Between two requests to wake it, as in the official SDK.
const RETRY_MS = 3_000 // Between two tries to connect.
const FAULTS_MAX = 3
const QUIET_MS = 10_000 // The silence that ends a turn if Muse does not say that it is over.

// The SHA-256 of the keys of emSign ECC Root CA - G3 and Comodo AAA Services root. Private keys
// below them became public, so the official SDK (linux/src/musegadget/tls.py) does not connect
// while they are trusted. Node may still trust them, and muse-client does not look.
const LEAKED = new Set([
  '8d417db2dd8bf5e3084d1e3f196d583849d81bdd4c00c70b9d39369e96b8c782',
  'bd153ed7b0434f6886b17bce8bbe84ed340c7132d702a8f4fa318f756ecbd6f3',
])

/** An error with words for a person, and without a secret. */
export class Told extends Error {
  text = '' // What Muse had said by then.
}

/** Words for a person. Only muse-client's own errors are quoted: others may hold anything. */
export function words(error) {
  if (error instanceof Told || /^Muse\w*Error$/.test(error?.name)) return error.message
  const code = [error?.cause?.code, error?.code].find((value) => typeof value === 'string')
  return code ?? error?.name ?? 'unknown error'
}

function distrustLeaked() {
  const key = (pem) => new X509Certificate(pem).publicKey.export({ type: 'spki', format: 'der' })
  const isLeaked = (pem) => LEAKED.has(createHash('sha256').update(key(pem)).digest('hex'))
  tls.setDefaultCACertificates(tls.getCACertificates().filter((pem) => !isLeaked(pem)))
}

/** muse-client, if it is the version that this plugin was written for. */
export async function library() {
  if (!tls.setDefaultCACertificates) {
    const found = process.versions.node
    throw new Told(`muse:gadget needs Node 22.19, 24.5 or newer, and this is ${found}`)
  }
  const read = async (...path) => JSON.parse(await readFile(join(FOLDER, ...path), 'utf8'))
  const wanted = (await read('package.json')).dependencies['muse-client']
  const found = await read('node_modules', 'muse-client', 'package.json').then(
    (its) => its.version,
    () => 'none',
  )
  if (found !== wanted) {
    const how = `cd "${FOLDER}" && npm ci --ignore-scripts`
    throw new Told(`muse-client ${wanted} is needed, installed: ${found}. Run: ${how}`)
  }
  distrustLeaked() // Before the first connection.
  return { ...(await import('muse-client')), ...(await import('muse-client/credentials')) }
}

export const isPaired = () => existsSync(join(PAIRING, 'pairing.json'))

/** muse-client, once a task can begin. This does not use the network. */
export async function ready() {
  const muse = await library()
  const setup = `node "${join(FOLDER, 'setup.mjs')}"`
  if (!isPaired()) throw new Told(`this computer is not paired with Muse. Run: ${setup} pair`)
  await muse.loadCredentials(PAIRING).catch(() => {
    throw new Told(`the pairing cannot be read. Run: ${setup} unpair, then ${setup} pair`)
  })
  return muse
}

/** What the promise gives, or 'time' after so many ms, or 'stop' once the signal is aborted. */
async function first(promise, ms, signal) {
  const other = Promise.withResolvers()
  const stop = () => other.resolve('stop')
  if (signal.aborted) stop()
  const timer = ms === Infinity ? undefined : setTimeout(other.resolve, ms, 'time')
  signal.addEventListener('abort', stop, { once: true })
  try {
    return await Promise.race([promise, other.promise])
  } finally {
    clearTimeout(timer)
    signal.removeEventListener('abort', stop)
  }
}

let dialing
/** Resolves when no connection is being made: that may renew the pairing, which has to be saved. */
export const settled = () => Promise.allSettled([dialing])

async function dial(muse, seen) {
  const options = await muse.loadAccountOptions(PAIRING)
  const onVMSelected = (vm, account) => Object.assign(seen, { vm, account })
  return muse.MuseClient.connect({ ...options, onVMSelected })
}

/** One try. After a stop it is undefined, and the connection is closed once it is there. */
async function tryOnce(muse, seen, signal) {
  const going = dial(muse, seen)
  const client = await first(going, Infinity, signal)
  if (client !== 'stop') return client
  dialing = going.then((late) => late.close(), () => {})
  return undefined
}

const isAsleep = ({ status, endpoint }) =>
  endpoint === '/v1/noise' && [502, 503, 504].includes(status)
const SAFE = 'Nothing was sent'
const OPEN_THE_APP = `Open the Muse app, wait a few seconds and send the task again. ${SAFE}`

/** Asks Muse to wake up. Returns how many ms to wait before asking again. */
async function wake({ vm, account }, signal) {
  const answer = await account.wakeVM(vm.id, signal).catch(() => ({}))
  if ([401, 403, 404].includes(answer.status)) {
    const why = `this device may not wake it (HTTP ${answer.status}); the pairing is still good`
    throw new Told(`Muse is asleep, and ${why}. ${OPEN_THE_APP}`)
  }
  const wanted = Number(answer.headers?.get('retry-after')) * 1000
  return Math.max(WAKE_GAP_MS, wanted || (answer.status === 429 ? 60_000 : 0))
}

/** Why another try would not help, or undefined. */
function refusal(error, faults) {
  const { status, endpoint } = error
  if (status === 401 && endpoint !== '/v1/noise') {
    const how = 'Unpair and pair again with setup.mjs'
    return new Told(`Muse no longer accepts this pairing. ${how}. ${SAFE}`)
  }
  if ((status >= 400 && status < 500) || faults === FAULTS_MAX) {
    return new Told(`Muse cannot be reached: ${words(error)}. ${SAFE}`)
  }
  return undefined
}

/** A connection, or undefined after a stop. Nothing is sent yet, so it may try again. */
export async function connect(muse, signal) {
  const end = performance.now() + WAKE_MS
  let askAt = 0
  let faults = 0
  while (!signal.aborted) {
    const seen = {}
    try {
      return await tryOnce(muse, seen, signal)
    } catch (error) {
      if (isAsleep(error)) {
        if (performance.now() >= askAt) askAt = (await wake(seen, signal)) + performance.now()
        if (performance.now() + RETRY_MS > end) {
          throw new Told(`Muse is asleep and did not wake up. ${OPEN_THE_APP}`)
        }
      } else {
        const why = refusal(error, ++faults)
        if (why) throw why
      }
    }
    await sleep(RETRY_MS, undefined, { signal }).catch(() => {})
  }
  return undefined
}

const plain = (name) => String(name ?? '-').replace(/[^\w.-]/g, '').slice(0, 40)
let traced
/** The names of events and states for the log, to see what Muse does. Never a text or an id. */
function trace(...names) {
  const line = names.map(plain).join(' ')
  if (line !== traced) process.stderr.write(`muse: ${line}\n`)
  traced = line
}

const FAILED = ['failed', 'errored', 'cancelled', 'canceled']
const GONE = ['interrupted', 'not_found'] // MuseTurn does not know that these are ends.
const OVER = ['completed', ...FAILED, ...GONE]
const IDLE = ['', 'idle', 'online']
const WIDGET = /\[\[hatch_widget:[\s\S]*?(\]\]|$)/g
const RESULT = /^\s*RESULT:/m
const APPROVAL =
  'RESULT: FAIL needs_approval: Muse waits for your decision. Open the Muse app, decide there, ' +
  'then go on with /send'
const QUESTION =
  'RESULT: FAIL needs_input: Muse shows a card. Answer it in the Muse app, or in words with /send'

const parentOf = (payload) => payload.reply_to_message_id || payload.parent_message_id
/** A task can have parts that other agents do. */
const isMain = ({ agent_id: agent, root_agent_id: root }) => !agent || !root || agent === root
const lines = (...parts) => parts.filter(Boolean).join('\n')

const needsApproval = ({ event, payload }) =>
  (event === 'agent.status' && payload.activity_code === 'needs_approval') ||
  (event === 'task.status' && payload.status === 'pending_user_confirmation')

function cardsIn({ event, payload }) {
  const cards = [payload.widgets ?? []].flat()
  if (event === 'delta.presentation' && payload.role !== 'user') cards.push(payload)
  return cards.map((card) => plain(card?.kind ?? card?.type ?? 'unknown'))
}

/** The answer to one message. MuseTurn collects it; this says what counts and when it ends. */
class Answer {
  cards = new Set()
  begun = new Set() // The tasks that were seen running.
  running = new Set() // Those that still run, without the parts of a task.
  early = new Set() // What still runs since before our message showed up. It may be ours.
  end // How the main task ended, as Muse says.
  last = performance.now()

  constructor(muse, chat, ack, isNew) {
    this.bare = muse.assistantMessageId
    this.chat = chat.id
    this.own = [ack.messageId, ack.replyToMessageId].filter(Boolean)
    this.open = isNew // In a new chat nothing belongs to an earlier message.
    this.isShown = isNew
    this.replays = chat.replays ??= new muse.ReplayScope()
    this.turn = new muse.MuseTurn({ sessionId: chat.id, ownsChat: true, replayScope: chat.replays })
  }

  text() {
    const texts = [...this.turn.replies.values()].map((reply) => reply.text.replace(WIDGET, ''))
    return texts.map((text) => text.trim()).filter(Boolean).join('\n\n')
  }

  /**
   * What follows our own message counts, until somebody else writes in the chat. So does what names
   * our message, a reply that was taken or a task that began. Without the tasks, this is the rule
   * of the official SDK (_ReplyReader in linux/src/musegadget/service.py).
   */
  counts({ event, payload, raw }) {
    const id = payload.message_id || raw.message_id || payload.id
    // A message of an earlier turn may come again. A status always says how it is now.
    const isStatus = event === 'agent.status' || event === 'task.status'
    if (id && !isStatus && this.replays.has(`message:${id}`)) return false
    if (event === 'message.user') {
      this.open = this.own.includes(id)
      this.isShown ||= this.open
      return this.open
    }
    const parent = parentOf(payload)
    const taken = [...this.turn.replies.keys()].map(this.bare)
    const isKnown = [id, parent].some((name) => name && taken.includes(this.bare(name)))
    return this.open || this.own.includes(parent) || isKnown || this.begun.has(payload.task_id)
  }

  /** Takes in an event. True if a person has to decide something before it goes on. */
  take(event) {
    const { payload, raw } = event
    const chat = payload.session_id || raw.session_id
    const isHere = !chat || chat === this.chat
    const counts = isHere && this.counts(event)
    const code = payload.activity_code ?? payload.status ?? ''
    trace(counts ? 'ours' : 'other', event.event, code || payload.kind)
    if (isHere && !counts && event.event === 'task.status') this.foresee(payload)
    if (!counts) return false
    this.last = performance.now()
    for (const card of cardsIn(event)) this.cards.add(card)
    if (event.event === 'task.status') this.heed(payload)
    if (event.event === 'agent.status') {
      if (IDLE.includes(code)) this.early.clear() // Nothing runs any more.
      // It works again, so what has ended was an earlier task.
      else if (!OVER.includes(code)) this.end = undefined
    }
    const status = GONE.includes(payload.status) ? 'cancelled' : payload.status
    this.turn.feed({ ...event, payload: { ...payload, status } })
    return needsApproval(event)
  }

  /** Muse may say that our task runs before it shows our message. */
  foresee(payload) {
    const { status, task_id: task } = payload
    if (OVER.includes(status)) this.early.delete(task)
    if (status !== 'running' || !task || this.isShown || !isMain(payload)) return
    if (!this.replays.has(`task:${task}`)) this.early.add(task)
  }

  heed(payload) {
    const { status, task_id: task } = payload
    const seen = this.begun.has(task)
    if (status === 'running' && task) this.begun.add(task)
    if (!isMain(payload)) return
    if (status === 'running' && task) this.running.add(task)
    if (!OVER.includes(status)) return (this.end = undefined)
    this.running.delete(task)
    this.early.delete(task)
    // An earlier task may end while ours goes on, or after it.
    if (!this.running.size && (seen || !this.end?.seen)) this.end = { status, seen }
  }

  /** How many ms without another event end the turn. */
  rest() {
    const quiet = Math.max(0, this.last + QUIET_MS - performance.now())
    const delay = this.turn.completionDelay() // Infinity while something is still open.
    if (this.turn.taskFinished) return Math.min(delay, quiet)
    if (this.early.size) return Infinity
    // The end of a task that nobody has seen begin does not count for MuseTurn. It may be of an
    // earlier task, which our message has ended; then more will come.
    if (this.end && !this.end.seen) {
      return this.end.status === 'completed' && !this.shown() ? Infinity : quiet
    }
    return Math.max(delay, quiet)
  }

  /** What there is so far: the text, and that there are cards. */
  shown() {
    const cards = [...this.cards].map((card) => `[Muse shows a card in the Muse app: ${card}]`)
    return lines(this.text(), ...cards)
  }

  /** The whole answer, once nothing more comes. */
  whole() {
    const status = this.end?.status
    if (GONE.includes(status)) throw new Told(`Muse stopped working on the task (${status})`)
    const text = this.text()
    const failed = FAILED.includes(status) && `Muse reports the task as ${status}`
    if (failed && !text) throw new Told(failed)
    const asks = this.cards.has('option') || (this.cards.size && !text)
    const result = failed ? `RESULT: FAIL ${failed}` : asks && QUESTION
    return lines(this.shown(), !RESULT.test(text) && result)
  }
}

export class Chat {
  /** Without an id it is a new one. Muse makes it when it gets the first message. */
  constructor(id) {
    this.id = id ?? randomUUID()
    this.isNew = !id
  }

  /** One turn: { stopped, text }. */
  async ask(muse, prompt, signal) {
    if (!prompt.trim()) throw new Told('the task is empty')
    const client = await connect(muse, signal)
    try {
      const sent = client && (await this.send(client, prompt, signal))
      return sent ? await this.listen(muse, client, sent, signal) : { stopped: true, text: '' }
    } finally {
      client?.close()
    }
  }

  /** What Muse says in this chat, or undefined if it does not know the chat. */
  async subscribe(client, signal) {
    try {
      return await client.subscribe({ sessionId: this.id, signal })
    } catch (error) {
      if (error.status === 404 || signal.aborted) return undefined
      throw new Told(`Muse did not open the chat: ${words(error)}. ${SAFE}`)
    }
  }

  /** Sends the task, once and never again. Undefined after a stop. */
  async send(client, prompt, signal) {
    const events = await this.subscribe(client, signal) // First, or a quick answer would be lost.
    if (signal.aborted) return undefined
    if (!events && !this.isNew) {
      throw new Told(`Muse does not know this chat, or no longer. Start a new task. ${SAFE}`)
    }
    try {
      const ack = await client.sendMessage(prompt, { sessionId: this.id, signal })
      this.isNew = false
      return { ack, events }
    } catch (error) {
      if (signal.aborted) return undefined
      const { status } = error
      if (status >= 400 && status < 500) {
        throw new Told(`Muse did not take the task (HTTP ${status})`)
      }
      const unsure = `Muse did not confirm the task (${words(error)}), so it may have arrived`
      throw new Told(`${unsure}. Look in the Muse app before you send it again`)
    }
  }

  async listen(muse, client, { ack, events }, signal) {
    const answer = new Answer(muse, this, ack, !events)
    try {
      answer.turn.acknowledge(ack)
      const stream = events ?? (await client.subscribe({ sessionId: this.id, signal }))
      return { stopped: false, text: await this.follow(stream, answer, signal) }
    } catch (error) {
      if (signal.aborted) return { stopped: true, text: answer.shown() }
      throw Object.assign(this.broken(error), { text: answer.shown() })
    } finally {
      answer.turn.retire()
    }
  }

  /** Reads until the answer is whole, and returns it. */
  async follow(stream, answer, signal) {
    const events = stream[Symbol.asyncIterator]()
    const lost = (error) => ({ done: true, error })
    while (true) {
      const next = await first(events.next().catch(lost), answer.rest(), signal)
      // Muse may close the connection as soon as it is done.
      if (next === 'time' || (next.done && answer.rest() === 0)) return answer.whole()
      // listen() has the words for it.
      if (next === 'stop' || next.done) throw next.error ?? new Error('no more events')
      if (answer.take(next.value)) return lines(answer.shown(), APPROVAL)
    }
  }

  broken(error) {
    if (error instanceof Told) return error
    if (error?.name === 'MuseProtocolError') {
      return new Told(`muse-client gave up: ${error.message}. The answer is in the Muse app`)
    }
    return new Told(
      'the connection to Muse broke after the task had arrived. Muse goes on with it, and the ' +
        'answer will be in the Muse app. Do not send the task again',
    )
  }
}
