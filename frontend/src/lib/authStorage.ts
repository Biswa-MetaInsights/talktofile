// LMS launches belong to this tab. Never replace a standalone login shared by
// other tabs. Provider selection also stays local to the launched tab.
const TOKEN_KEY = 'ttf_token'
const LTI_TOKEN_KEY = 'ttf_lti_token'
const LTI_SESSION_KEY = 'ttf_lti_session'

export const isLtiSession = () => sessionStorage.getItem(LTI_SESSION_KEY) === '1'

export function startLtiSession(token: string) {
  sessionStorage.setItem(LTI_TOKEN_KEY, token)
  sessionStorage.setItem(LTI_SESSION_KEY, '1')
}

export function endLtiSession() {
  sessionStorage.removeItem(LTI_TOKEN_KEY)
  sessionStorage.removeItem(LTI_SESSION_KEY)
}

export function readAuthToken(): string | null {
  return isLtiSession() ? sessionStorage.getItem(LTI_TOKEN_KEY) : localStorage.getItem(TOKEN_KEY)
}

export function writeAuthToken(token: string) {
  if (isLtiSession()) sessionStorage.setItem(LTI_TOKEN_KEY, token)
  else localStorage.setItem(TOKEN_KEY, token)
}

export function clearAuthToken() {
  if (isLtiSession()) sessionStorage.removeItem(LTI_TOKEN_KEY)
  else localStorage.removeItem(TOKEN_KEY)
}
