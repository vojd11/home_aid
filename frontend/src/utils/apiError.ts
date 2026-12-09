/**
 * Turn an API error into text that is safe to render.
 *
 * FastAPI sends `detail` as a string for most errors, but as an array of
 * objects for validation errors (422). Rendering that array directly makes
 * React throw, so always go through this helper.
 */
export function getApiErrorMessage(error: unknown, fallback: string): string {
  const detail = (error as any)?.response?.data?.detail

  if (typeof detail === 'string' && detail.trim()) {
    return detail
  }

  if (Array.isArray(detail)) {
    const messages = detail
      .map((item: any) => {
        if (typeof item === 'string') return item
        const message = typeof item?.msg === 'string' ? item.msg : ''
        // `loc` looks like ["body", "quantity"]; keep only the field name
        const field = Array.isArray(item?.loc)
          ? item.loc.filter((part: unknown) => !['body', 'query', 'path'].includes(String(part))).join('.')
          : ''
        return field && message ? `${field}: ${message}` : message
      })
      .filter(Boolean)

    if (messages.length > 0) {
      return messages.join('; ')
    }
  }

  return fallback
}
