// Kept in sync with backend/constants.py. Never display data from an old server.
export const EXPECTED_BUILD = 'korpus-live-only-2'
export const SERVER_MISMATCH = 'Подключён старый или несовместимый сервер КОРПУСА. Остановите старый экземпляр и запустите обновлённую версию.'

export function compatibleApiResponse(response) {
  const build = response.headers.get('X-Korpus-Build')
  // Proxies can return errors without our header. They cannot provide data.
  return response.ok ? build === EXPECTED_BUILD : !build || build === EXPECTED_BUILD
}

export function compatibleSession(data) {
  return Boolean(data && data.mode === 'live' && data.build === EXPECTED_BUILD)
}
