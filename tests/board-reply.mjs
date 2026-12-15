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
  const submit = () => method === 'Enter' ? input.onkeydown({ key: 'Enter' }) : go.onclick()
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
