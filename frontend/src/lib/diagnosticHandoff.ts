import type { LocationQuery } from 'vue-router'

export function diagnosticHandoff(
  version: string,
  ordinal: number,
  requestId?: string,
  context: LocationQuery = {},
) {
  return {
    name: 'problem-workspace',
    params: { id: version },
    query: { ...context, selfTestSample: String(ordinal + 1), selfTestDiagnostic: requestId },
  }
}
