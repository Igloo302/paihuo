// muse:gadget for paihuo: the lines of JSON between paihuo and muse.mjs.
import { Chat, Told, ready, settled, words } from './muse.mjs'

let chat // paihuo starts one process for every session.
let turn // The AbortController of the last turn.
let running // Resolves when that turn has been answered.
let leaving = false
let permission = 'readonly' // _meta.paihuo.permission; missing means readonly.

const ALLOW =
  'Sending to Muse needs work permission: write "permission": "work" for muse in plugins.json'

function permissionIn(params) {
  const told = params?._meta?.paihuo
  permission = told?.permission === 'work' ? 'work' : 'readonly'
}

function maySend() {
  return permission === 'work'
}

function send(message) {
  process.stdout.write(JSON.stringify({ jsonrpc: '2.0', ...message }) + '\n')
}

function refuse(id, error, code = -32000) {
  send({ id, error: { code, message: words(error).replace(/\s+/g, ' ') } })
}

function update(sessionUpdate, fields) {
  const params = { sessionId: chat.id, update: { sessionUpdate, ...fields } }
  send({ method: 'session/update', params })
}

function say(text) {
  if (text) update('agent_message_chunk', { content: { type: 'text', text } })
}

async function answer(id, parts, signal) {
  // While a tool call is open, paihuo does not take silence for a fault.
  update('tool_call', { toolCallId: 'turn', title: 'Waiting for Muse', status: 'in_progress' })
  try {
    const prompt = parts.map((part) => part.text ?? '').join('')
    const { stopped, text } = await chat.ask(await ready(), prompt, signal)
    say(text) // Only now: until the end Muse may put another text in its place.
    if (stopped && leaving) throw new Told('the plugin was ended')
    if (!stopped && !text) throw new Told('the answer is empty')
    send({ id, result: { stopReason: stopped ? 'cancelled' : 'end_turn' } })
  } catch (error) {
    say(error.text)
    refuse(id, error)
  }
}

const HANDLES = {
  initialize({ id }) {
    const agentCapabilities = { sessionCapabilities: { resume: {} } }
    send({ id, result: { protocolVersion: 1, agentCapabilities } })
  },
  async 'session/new'({ id, params }) {
    permissionIn(params)
    await ready()
    chat = new Chat()
    send({ id, result: { sessionId: chat.id } })
  },
  async 'session/resume'({ id, params }) {
    permissionIn(params)
    await ready()
    chat = new Chat(params.sessionId)
    send({ id, result: {} })
  },
  'session/prompt'({ id, params }) {
    if (!maySend()) {
      refuse(id, new Told(ALLOW))
      return
    }
    turn = new AbortController()
    running = answer(id, params.prompt, turn.signal)
  },
  'session/cancel'() {
    turn?.abort()
  },
}

async function handle(message) {
  const known = HANDLES[message.method]
  try {
    if (known) await known(message)
    else if (message.id !== undefined) refuse(message.id, new Told('method not found'), -32601)
  } catch (error) {
    refuse(message.id, error)
  }
}

/** Node's own reader of lines also cuts at U+2028, which may be in a task. */
async function* linesOf(input) {
  let rest = ''
  for await (const chunk of input.setEncoding('utf8')) {
    const parts = (rest + chunk).split('\n')
    rest = parts.pop()
    yield* parts
  }
}

async function leave() {
  leaving = true
  turn?.abort()
  await running
  await settled() // paihuo waits for 2 seconds.
  process.stdout.write('', () => process.exit(0)) // Else the end of a long answer is lost.
}

// If paihuo is killed, nobody reads any more. leave() still has something to finish then.
for (const output of [process.stdout, process.stderr]) output.on('error', () => {})
process.on('SIGTERM', leave)
for await (const line of linesOf(process.stdin)) handle(JSON.parse(line))
await leave()
