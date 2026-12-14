// Preferences are optional. Browsers can throw even on access to localStorage.
export function readPreference(key: string) {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}
export function writePreference(key: string, value: string) {
  try {
    localStorage.setItem(key, value)
  } catch {
    // The reactive value remains available in this tab.
  }
}
