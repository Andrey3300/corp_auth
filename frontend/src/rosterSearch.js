// A name from SSO can be newer or older than the ESI names cache. Search both
// only for an identity already matched to a roster record by its exact ID.
// This helper filters the stored snapshot; it never adds website users to it.
export function rosterMatches(member, query) {
  const needle = String(query || '').trim().toLowerCase()
  const values = [member?.name, member?.site_name, member?.id]
  return !needle || values.some(value => value != null && String(value).toLowerCase().includes(needle))
}
