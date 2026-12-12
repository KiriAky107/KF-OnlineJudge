import { computed, onScopeDispose, ref, watch } from 'vue'
import { t } from '../i18n/index.ts'
export type Language = 'c' | 'cpp' | 'python' | 'java' | 'rust'
export const languageLabels: Record<Language, string> = {
  c: 'C17',
  cpp: `C++20`,
  python: `Python 3.13`,
  java: `Java 21`,
  rust: `Rust`,
}
export const codeTemplates = computed<Record<Language, string>>(() => {
  const comment = t('在这里编写你的解法')
  return {
    c: '#include <stdio.h>\n\nint main(void) {\n    return 0;\n}\n',
    cpp: `#include <iostream>\nusing namespace std;\n\nint main() {\n    // ${comment}\n    return 0;\n}\n`,
    python: `# ${comment}\n\n`,
    java: `public class Main {\n    public static void main(String[] args) throws Exception {\n        // ${comment}\n    }\n}\n`,
    rust: `use std::io::{self, Read};\n\nfn main() {\n    let mut input = String::new();\n    io::stdin().read_to_string(&mut input).unwrap();\n    // ${comment}\n}\n`,
  }
})
// This one-shot handoff stays in this tab's memory, never in browser storage.
type GuestDraft = { version: string; language: Language; code: string }
let handoff: (GuestDraft & { owner?: string }) | undefined

export function keepGuestDraft(draft: GuestDraft) {
  handoff = { ...draft }
}

export function bindGuestDraft(owner: string) {
  if (handoff && !handoff.owner) handoff.owner = owner
  else handoff = undefined
}

export function takeGuestDraft(owner: string, version: string) {
  const draft = handoff
  handoff = undefined
  return draft?.owner === owner && draft.version === version ? draft : undefined
}

export function discardGuestDraft() {
  handoff = undefined
}

const prefix = 'kf-oj:code-draft:'

function removeDrafts(storage: Storage) {
  for (let i = storage.length - 1; i >= 0; i--) {
    const key = storage.key(i)
    if (key?.startsWith(prefix)) storage.removeItem(key)
  }
}

function clearLegacyDrafts() {
  // Problem-only keys have no verifiable owner.
  try {
    removeDrafts(localStorage)
  } catch {
    // Storage may be disabled.
  }
}

export function clearCodeDrafts() {
  discardGuestDraft()
  clearLegacyDrafts()
  try {
    removeDrafts(sessionStorage)
  } catch {
    // The reactive editor still resets when the session changes.
  }
}

export function useCodeDraft(
  accountId: () => string | undefined,
  versionId: () => string | undefined,
  problemTemplate: (language: Language) => string | undefined = () => undefined,
) {
  clearLegacyDrafts()
  let key: string | undefined
  const language = ref<Language>('cpp')
  const drafts = ref<Partial<Record<Language, string>>>({})
  const state = ref<'initial' | 'saved' | 'changed' | 'unavailable'>('initial')
  let timer: ReturnType<typeof setTimeout> | undefined
  function load() {
    if (!key) return
    try {
      const raw = sessionStorage.getItem(key)
      if (raw) {
        const saved: unknown = JSON.parse(raw)
        if (
          saved &&
          typeof saved === 'object' &&
          'version' in saved &&
          (saved.version === 1 || saved.version === 2) &&
          'drafts' in saved &&
          saved.drafts &&
          typeof saved.drafts === 'object'
        ) {
          const storedDrafts = saved.drafts as Record<string, unknown>
          for (const lang of Object.keys(codeTemplates.value) as Language[]) {
            const value = storedDrafts[lang]
            if (
              typeof value === 'string' &&
              (saved.version === 2 || value !== codeTemplates.value[lang])
            )
              drafts.value[lang] = value
          }
          if ('language' in saved && Object.hasOwn(codeTemplates.value, String(saved.language)))
            language.value = saved.language as Language
          state.value = 'saved'
        }
      }
    } catch {
      state.value = 'unavailable'
    }
  }
  const code = computed({
    get: () =>
      drafts.value[language.value] ??
      problemTemplate(language.value) ??
      codeTemplates.value[language.value],
    set: (value) => {
      drafts.value[language.value] = value
    },
  })
  function save() {
    clearTimeout(timer)
    if (!key) {
      state.value = 'unavailable'
      return
    }
    try {
      sessionStorage.setItem(
        key,
        JSON.stringify({
          version: 2,
          language: language.value,
          drafts: drafts.value,
        }),
      )
      state.value = 'saved'
    } catch {
      state.value = 'unavailable'
    }
  }
  let resetting = false
  watch(
    [accountId, versionId],
    ([owner, version], [previousOwner]) => {
      if (owner === previousOwner) flushPendingDraft()
      clearTimeout(timer)
      resetting = true
      key = owner && version ? prefix + owner + ':' + version : undefined
      drafts.value = {}
      language.value = 'cpp'
      state.value = 'initial'
      load()
      resetting = false
    },
    { immediate: true, flush: 'sync' },
  )
  watch(
    [drafts, language],
    () => {
      if (resetting) return
      state.value = 'changed'
      clearTimeout(timer)
      timer = setTimeout(save, 400)
    },
    // Mark pending changes before a lifecycle event can run in the same tick.
    { deep: true, flush: 'sync' },
  )
  function flushPendingDraft() {
    if (state.value === 'changed') save()
  }
  function onVisibilityChange() {
    if (document.visibilityState === 'hidden') flushPendingDraft()
  }
  window.addEventListener('pagehide', flushPendingDraft)
  document.addEventListener('visibilitychange', onVisibilityChange)
  onScopeDispose(() => {
    flushPendingDraft()
    clearTimeout(timer)
    window.removeEventListener('pagehide', flushPendingDraft)
    document.removeEventListener('visibilitychange', onVisibilityChange)
  })
  function restoreTemplate() {
    delete drafts.value[language.value]
  }
  const edited = computed(
    () => code.value !== (problemTemplate(language.value) ?? codeTemplates.value[language.value]),
  )
  return { language, code, state, save, restoreTemplate, edited }
}
