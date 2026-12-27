import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'
import { setImmediate } from 'node:timers/promises'

const html = readFileSync('codex/board.html', 'utf8')
const script = html.split('<script>')[1].split('function render(')[0]
const calls = []
const copied = []
const elements = []
const document = {
  getElementById: () => ({ textContent: '{}' }),
  createElement(tag) {
    const node = { tag, append() { return undefined }, contains: () => false, querySelectorAll: () => [], replaceWith() { return undefined }, replaceChildren() { return undefined }, querySelector: s => s === '.time' ? {} : null, setAttribute() { return undefined }, style: {}, dataset: {} }
    elements.push(node)
    return node
  },
}
const window = { openai: { sendFollowUpMessage: async ({ prompt }) => calls.push(prompt) } }
const context = vm.createContext({ document, window, navigator: { clipboard: { writeText: async s => copied.push(s) } } })
vm.runInContext(script + '\nfunction render() {}', context)
const worker = { run: 'job', name: 'job', role: 'coder', ask: { kind: 'QUESTION', text: 'Which?' }, resume: 'cw coder -r abc' }
for (const method of ['click', 'Enter', 'fallback']) {
  elements.length = 0
  context.worker = worker
  vm.runInContext("cards.set('job', {w: worker, ...buildCard(worker)})", context)
  const input = elements.find(e => e.tag === 'input')
  const go = elements.find(e => e.textContent === 'Send answer to lead')
  const submit = () => method === 'Enter' ? input.onkeydown({ key: 'Enter', preventDefault() { return undefined } }) : go.onclick()
  const count = calls.length
  for (const answer of ['', '   ', ' yes ']) {
    input.value = answer
    input.oninput()
    assert.equal(go.disabled, !answer.trim())
    if (method === 'fallback') window.openai = null
    submit()
    await setImmediate()
    assert.equal(copied.length, Number(!!answer.trim() && method === 'fallback'))
    assert.equal(calls.length, count + Number(!!answer.trim() && method !== 'fallback'))
  }
  assert.match((method === 'fallback' ? copied : calls).at(-1), /abc.*yes$/)
  assert.ok(elements.some(e => (method === 'fallback' ? /copied/i : /sent/i).test(e.textContent)))
}

// Without window.openai the answer goes over the standard ui/message bridge (T3 Code).
elements.length = 0
const sent = []
window.parent = { postMessage: m => sent.push(m) }
vm.runInContext("notes.clear(); cards.set('job', {w: worker, ...buildCard(worker)})", context)
const answerBox = elements.find(e => e.tag === 'input')
answerBox.value = 'yes'
answerBox.oninput()
elements.find(e => e.textContent === 'Send answer to lead').onclick()
assert.equal(sent.length, 1)
assert.equal(sent[0].method, 'ui/message')
assert.equal(sent[0].params.role, 'user')
assert.equal(sent[0].params.content[0].type, 'text')
assert.match(sent[0].params.content[0].text, /abc.*yes$/)
assert.equal(vm.runInContext("notes.get('job')", context), 'Sending your answer…')
context.replyId = sent[0].id
vm.runInContext('pending.get(replyId).resolve({})', context)
await setImmediate()
assert.equal(vm.runInContext("notes.get('job')", context), 'Sent to the lead.')
assert.equal(vm.runInContext("drafts.has('job')", context), false)

elements.length = 0
context.done = { ...worker, ask: null, state: 'done' }
vm.runInContext("expanded.add('job'); details.set('job', {ok: true, test: 'test output'}); buildCard(done)", context)
assert.ok(elements.some(e => e.dataset.log === 'test' && e.textContent === 'test output'))
const resume = elements.find(e => e.textContent === worker.resume)
resume.onclick()
await setImmediate()
assert.equal(copied.at(-1), worker.resume)

// A restored widget may carry another thread's tool output. Only a fresh host call can populate it.
const updates = []
const polls = []
const restored = { thread: 'previous', workers: [], budget: 'stale' }
const list = { querySelectorAll: () => [], append() { return undefined } }
let receive
const host = {
  addEventListener(_type, listener) { receive = listener },
  parent: {
    postMessage({ id, method, params }) {
      if (method === 'ui/notifications/size-changed') sizes.push(params.height)
      if (method === 'ui/initialize') receive({ data: { jsonrpc: '2.0', id, result: {} } })
    },
  },
  openai: {
    toolOutput: restored,
    async callTool(name, args) {
      polls.push([name, Object.keys(args)])
      if (hold) return new Promise(resolve => delayed.push(resolve))
      return { structuredContent: { thread: 'current', workers: [], budget: 'fresh' } }
    },
  },
}
const page = {
  ...document,
  getElementById(id) {
    if (id === 'list') return list
    if (id === 'budget') return { set textContent(value) { updates.push(value) } }
    return { textContent: '{}' }
  },
}
const sizes = []
const delayed = []
let hold = false
let tick
let now = 1e6
class ResizeObserver {
  constructor(callback) { this.callback = callback }
  observe() { this.callback() }
}
page.documentElement = { getBoundingClientRect: () => ({ height: 120.4 }) }
vm.runInNewContext(html.split('<script>')[1].split('</script>')[0], { document: page, window: host, ResizeObserver, Date: { now: () => now }, setInterval(callback) { tick = callback } })
await setImmediate()
receive({ data: { jsonrpc: '2.0', method: 'ui/notifications/tool-result', params: restored } })
assert.deepEqual(polls, [['crew_status', []]])
assert.deepEqual(updates, ['fresh'])
assert.deepEqual(sizes, [121])

// One refresh at a time; a call the host never answers stops blocking after 10 s.
page.visibilityState = 'visible'
hold = true
tick()
tick()
assert.equal(polls.length, 2)
now += 10_000
tick()
assert.equal(polls.length, 3)

delayed[1]({ workers: [], budget: 'newest' })
await setImmediate()
delayed[0]({ workers: [], budget: 'obsolete' })
await setImmediate()
assert.deepEqual(updates, ['fresh', 'newest'])

// A standalone panel has no host bridge. Copy directly and preserve the draft.
const standalone = {}
standalone.parent = standalone
const panelContext = vm.createContext({ document, window: standalone, worker, navigator: context.navigator })
elements.length = 0
vm.runInContext(script + "\ncards.set('job', {w: worker, ...buildCard(worker)})", panelContext)
const panelInput = elements.find(e => e.tag === 'input')
panelInput.value = 'main'
panelInput.oninput()
const beforeComposition = copied.length
panelInput.onkeydown({ key: 'Enter', isComposing: true })
assert.equal(copied.length, beforeComposition)
elements.find(e => e.textContent === 'Copy answer for chat').onclick()
await setImmediate()
assert.match(copied.at(-1), /abc.*main$/)
assert.equal(vm.runInContext("drafts.get('job')", panelContext), 'main')
assert.match(vm.runInContext("notes.get('job')", panelContext), /^Copied/)

panelContext.navigator = {}
vm.runInContext("send(worker, 'main')", panelContext)
await setImmediate()
assert.match(vm.runInContext("notes.get('job')", panelContext), /Copy this.*abc.*main$/)
assert.equal(vm.runInContext("drafts.get('job')", panelContext), 'main')
