import type { components } from '../api/generated/schema'

type Board = components['schemas']['ContestStandings']

export function standingsPoll() {
  let remaining = 10
  let waiting = false

  return (ended: boolean, live: boolean, result?: Pick<Board, 'frozen' | 'rows'>, failures = 0) => {
    if (result) {
      if (!ended) return live ? 15000 : 30000
      if (result.frozen) return 60000
      waiting = result.rows.some((row) =>
        row.cells.some((cell) => !cell.frozen && cell.pending > 0),
      )
      if (!waiting) return
    }
    // Once judging is all that remains, failed reads also consume the refresh budget.
    if (waiting && remaining-- <= 0) return 'paused'
    return result ? 30000 : Math.min(60000, 5000 * 2 ** failures)
  }
}

export function resolverReplay(sequence: components['schemas']['ContestResolver']) {
  const rows = sequence.initial.rows.slice()
  const previous: Board['rows'] = []
  return (target: number) => {
    // Only restore the moved row. Never write final ranks into reversible event data.
    while (previous.length > target && previous.length > 0) {
      const event = sequence.events[previous.length - 1]!
      rows.splice(event.to_position - 1, 1)
      rows.splice(event.from_position - 1, 0, previous.pop()!)
    }
    while (previous.length < target && previous.length < sequence.events.length) {
      const event = sequence.events[previous.length]!
      previous.push(rows.splice(event.from_position - 1, 1)[0]!)
      rows.splice(event.to_position - 1, 0, event.row)
    }
    const finished = previous.length === sequence.events.length
    return {
      index: previous.length,
      board: {
        ...sequence.initial,
        rows: finished
          ? rows.map((row, position) => ({ ...row, rank: sequence.final_ranks[position]! }))
          : rows.slice(),
      },
    }
  }
}
