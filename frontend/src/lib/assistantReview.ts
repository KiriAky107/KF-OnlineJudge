export function skipsSubmissionEvidence(question: string): boolean {
  return /(?:不要|不用|别|无需).{0,10}(?:读取|查看|看|分析|复盘|用).{0,12}(?:提交|评测)|\b(?:do not|don't|without)\b.{0,28}\b(?:read|use|review|inspect|check)\b.{0,24}\bsubmission/i.test(
    question,
  )
}

export function isLatestSubmissionQuestion(question: string): boolean {
  if (/多少|几次|统计|记录列表|\bhow many\b/i.test(question)) return false
  return /(?:刚.{0,5}提交|(?:最新|最近|最后).{0,6}(?:提交|评测)|(?:latest|last|most recent)\s+(?:code\s+)?submission|(?:i|my)\s+just\s+submitted)/i.test(
    question,
  )
}

export function isSubmissionReviewQuestion(question: string, hasTarget: boolean): boolean {
  const text = question.trim()
  if (/^(?:什么是|如何(?:实现|设计)|怎么(?:实现|设计))/.test(text)) return false
  if (hasTarget && /(?:对拍|缩减反例|边界测量|测.{0,5}边界|诊断|刚才的结果)/.test(text)) return true
  if (/(?:复盘|回顾)/.test(text)) {
    return hasTarget || /(?:提交|评测|判题|代码)/.test(text) || /^(?:帮我|请|先)?复盘/.test(text)
  }
  if (/^(?:能不能|请|帮我)?\s*(?:分析|检查|看一下|看下).{0,20}(?:提交|评测结果)/.test(text))
    return true
  return (
    ((hasTarget || /提交|评测/.test(text)) &&
      /为什么.*(?:没有通过|没过|错了|判错|报错|超时|\bWA\b|\bTLE\b|\bRE\b)/i.test(text)) ||
    /\b(?:why|review|check|inspect|look at)\b.*\b(?:submission|submitted code)\b/i.test(text)
  )
}
