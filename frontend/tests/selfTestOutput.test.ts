import assert from 'node:assert/strict'
import test from 'node:test'
import {
  compareSelfTestOutput,
  diffOutput,
  outputPreview,
  presentationDifference,
} from '../src/lib/selfTestOutput.ts'

test('compares original bytes and aligns whitespace differences without adding text', () => {
  const expected = 'α  \nvalue\n'
  const actual = 'α\nvalue'
  const bytes = new TextEncoder().encode(expected)
  assert.equal(compareSelfTestOutput(bytes, expected), 'accepted')
  assert.equal(compareSelfTestOutput(bytes, actual), 'presentation_error')
  assert.equal(compareSelfTestOutput(bytes, 'α\nother'), 'wrong_answer')
  assert.equal(compareSelfTestOutput(bytes, 'α\nvalue\f'), 'wrong_answer')
  assert.deepEqual(presentationDifference(expected, actual), { kind: 'whitespace' })
  assert.deepEqual(presentationDifference('value\n', 'value'), { kind: 'missing-newline' })
  assert.deepEqual(presentationDifference('value\r\n', 'value\r'), { kind: 'whitespace' })
  assert.deepEqual(presentationDifference('α\nvalue\n', 'α\nvalue  \n'), {
    kind: 'extra-trailing-space',
    line: 2,
  })

  const rows = diffOutput(expected, actual)
  assert.deepEqual(
    rows.map(({ expected, actual }) => [expected?.number, actual?.number]),
    [
      [1, 1],
      [2, 2],
      [3, undefined],
    ],
  )
  assert.deepEqual(rows[0]?.expected?.segments.at(-1), { text: '  ', changed: true })
  assert.deepEqual(rows[0]?.actual?.segments.at(-1), { text: '', changed: true })
  assert.equal(rows[2]?.changed, true)
  assert.equal(diffOutput('a\nextra\nb\n', 'a\nb\n')[2]?.actual?.number, 2)
  assert.equal(diffOutput('a\r\n', 'a\n')[0]?.expected?.lineEndingChanged, true)
  assert.deepEqual(outputPreview('a'.repeat(8191) + '😀\n'), {
    text: 'a'.repeat(8191),
    truncated: true,
  })
})
