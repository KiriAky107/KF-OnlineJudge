const previewLimit = 8192
const encoder = new TextEncoder()
const decoder = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true })

export function compareSelfTestOutput(expected: Uint8Array, actual: string) {
  const output = encoder.encode(actual)
  if (
    expected.length === output.length &&
    expected.every((byte, index) => byte === output[index])
  ) {
    return 'accepted'
  }
  const isContent = (byte: number) => byte !== 32 && byte !== 9 && byte !== 13 && byte !== 10
  const content = expected.filter(isContent)
  const actualContent = output.filter(isContent)
  return content.length === actualContent.length &&
    content.every((byte, index) => byte === actualContent[index])
    ? 'presentation_error'
    : 'wrong_answer'
}

const lineBreak = /\r\n|[\r\n]/g

export function presentationDifference(expected: string, actual: string) {
  if (
    (expected === actual + '\n' && !actual.endsWith('\r')) ||
    expected === actual + '\r\n' ||
    expected === actual + '\r'
  ) {
    return { kind: 'missing-newline' } as const
  }
  const expectedLines = expected.split(lineBreak)
  const actualLines = actual.split(lineBreak)
  const lineIndex = expectedLines.findIndex((line, index) => line !== actualLines[index])
  if (
    lineIndex >= 0 &&
    expectedLines.length === actualLines.length &&
    expected.match(lineBreak)?.join('|') === actual.match(lineBreak)?.join('|') &&
    expectedLines.every((line, index) =>
      index === lineIndex
        ? actualLines[index]!.length > line.length &&
          actualLines[index]!.startsWith(line) &&
          /^[ \t]+$/.test(actualLines[index]!.slice(line.length))
        : line === actualLines[index],
    )
  ) {
    return { kind: 'extra-trailing-space', line: lineIndex + 1 } as const
  }
  return { kind: 'whitespace' } as const
}

export function outputPreview(text: string) {
  const bytes = encoder.encode(text)
  if (bytes.length <= previewLimit) return { text, truncated: false }
  let end = previewLimit
  // Move to the beginning of the first omitted code point.
  while ((bytes[end]! & 0xc0) === 0x80) end--
  if (bytes[end - 1] === 13 && bytes[end] === 10) end--
  return { text: decoder.decode(bytes.subarray(0, end)), truncated: true }
}

export function firstDifference(expected: string, actual: string) {
  const left = expected.split(lineBreak)
  const right = actual.split(lineBreak)
  const leftEndings = expected.match(lineBreak) ?? []
  const rightEndings = actual.match(lineBreak) ?? []
  for (let i = 0; i < left.length; i++) {
    if (left[i] === right[i] && leftEndings[i] === rightEndings[i]) continue
    const a = Array.from(left[i]!)
    const b = Array.from(right[i] ?? '')
    let column = 0
    while (column < a.length && a[column] === b[column]) column++
    return { line: i + 1, column: column + 1 }
  }
  return null
}

type Match = [expected: number, actual: number]

function matchingItems(expected: string[], actual: string[]): Match[] {
  const matches: Match[] = []
  let start = 0
  let leftEnd = expected.length
  let rightEnd = actual.length
  while (start < leftEnd && start < rightEnd && expected[start] === actual[start]) {
    matches.push([start, start])
    start++
  }
  while (start < leftEnd && start < rightEnd && expected[leftEnd - 1] === actual[rightEnd - 1]) {
    leftEnd--
    rightEnd--
  }
  const leftSize = leftEnd - start
  const rightSize = rightEnd - start
  // Keep worst-case work bounded for outputs with many short lines or one very long line.
  if (leftSize > 0 && rightSize > 0 && leftSize * rightSize <= 250_000) {
    const stride = rightSize + 1
    const lengths = new Uint16Array((leftSize + 1) * stride)
    for (let i = leftSize - 1; i >= 0; i--) {
      for (let j = rightSize - 1; j >= 0; j--) {
        const cell = i * stride + j
        lengths[cell] =
          expected[start + i] === actual[start + j]
            ? 1 + lengths[cell + stride + 1]!
            : Math.max(lengths[cell + stride]!, lengths[cell + 1]!)
      }
    }
    let i = 0
    let j = 0
    while (i < leftSize && j < rightSize) {
      if (expected[start + i] === actual[start + j]) {
        matches.push([start + i, start + j])
        i++
        j++
      } else if (lengths[(i + 1) * stride + j]! >= lengths[i * stride + j + 1]!) {
        i++
      } else {
        j++
      }
    }
  } else {
    // Retain unchanged positions within a large unmatched region.
    for (let offset = 0; offset < Math.min(leftSize, rightSize); offset++) {
      const index = start + offset
      if (expected[index] === actual[index]) matches.push([index, index])
    }
  }
  for (let index = leftEnd; index < expected.length; index++) {
    matches.push([index, rightEnd + index - leftEnd])
  }
  matches.push([expected.length, actual.length])
  return matches
}

type Segment = { text: string; changed: boolean }

function characterDiff(expected: string, actual: string): [Segment[], Segment[]] {
  if (expected === actual)
    return [[{ text: expected, changed: false }], [{ text: actual, changed: false }]]
  const left = Array.from(expected)
  const right = Array.from(actual)
  const segments: [Segment[], Segment[]] = [[], []]
  let i = 0
  let j = 0
  for (const [nextI, nextJ] of matchingItems(left, right)) {
    if (i < nextI || j < nextJ) {
      segments[0].push({ text: left.slice(i, nextI).join(''), changed: true })
      segments[1].push({ text: right.slice(j, nextJ).join(''), changed: true })
    }
    const character = left[nextI]
    if (character !== undefined) {
      for (const side of segments) {
        const last = side.at(-1)
        if (last?.changed === false) last.text += character
        else side.push({ text: character, changed: false })
      }
    }
    i = nextI + 1
    j = nextJ + 1
  }
  return segments
}

type Cell = { number: number; segments: Segment[]; lineEndingChanged: boolean }
type Row = { expected: Cell | null; actual: Cell | null; changed: boolean }

export function diffOutput(expected: string, actual: string): Row[] {
  const left = expected.split(lineBreak)
  const right = actual.split(lineBreak)
  const leftEndings = expected.match(lineBreak) ?? []
  const rightEndings = actual.match(lineBreak) ?? []
  const rows: Row[] = []
  function addRow(i: number | null, j: number | null) {
    const a = i === null ? '' : left[i]!
    const b = j === null ? '' : right[j]!
    const lineEndingChanged =
      i !== null &&
      j !== null &&
      leftEndings[i] !== undefined &&
      rightEndings[j] !== undefined &&
      leftEndings[i] !== rightEndings[j]
    const [expected, actual] = characterDiff(a, b)
    rows.push({
      expected: i === null ? null : { number: i + 1, segments: expected, lineEndingChanged },
      actual: j === null ? null : { number: j + 1, segments: actual, lineEndingChanged },
      changed: i === null || j === null || a !== b || lineEndingChanged,
    })
  }
  let i = 0
  let j = 0
  for (const [nextI, nextJ] of matchingItems(left, right)) {
    while (i < nextI || j < nextJ) {
      addRow(i < nextI ? i++ : null, j < nextJ ? j++ : null)
    }
    if (nextI < left.length) addRow(nextI, nextJ)
    i = nextI + 1
    j = nextJ + 1
  }
  return rows
}
