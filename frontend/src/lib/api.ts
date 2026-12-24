import axios from 'axios'
import { safariStorage } from '../utils/safariStorage'

const API_BASE_URL = import.meta.env.VITE_API_URL ?? 'http://localhost:8000'

export const api = axios.create({
  baseURL: `${API_BASE_URL}/api/v1`,
  headers: {
    'Content-Type': 'application/json',
  },
})

// Requests to these paths answer 401 for wrong credentials or a bad refresh
// token. A refresh cannot help there, so they are never retried.
const NO_REFRESH_PATHS = ['/auth/login', '/auth/register', '/auth/refresh']

// Forget both tokens (sign-out, or a session the server rejected)
function clearTokens() {
  safariStorage.removeItem('access_token')
  safariStorage.removeItem('refresh_token')
}

// Request interceptor to add the auth token
api.interceptors.request.use((config) => {
  const token = safariStorage.getItem('access_token')
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

// Only one refresh runs at a time. Requests that fail with 401 while it is
// running wait for the same promise instead of each starting their own.
let refreshPromise: Promise<string> | null = null

// The tokens in storage were replaced while a refresh was running: someone
// signed in again, or another tab refreshed. The stored session is fine, only
// the refresh that was started for the old one is void.
class SessionReplacedError extends Error {}

// Throw unless the refresh token that was sent is still the stored one. The
// answer to a refresh, good or bad, says nothing about any other session.
function assertSameSession(sentRefreshToken: string) {
  const stored = safariStorage.getItem('refresh_token')
  if (!stored) {
    throw new Error('Signed out during the token refresh')
  }
  if (stored !== sentRefreshToken) {
    throw new SessionReplacedError('The session changed during the token refresh')
  }
}

// Exchange the refresh token for a new pair, store it, and return the new
// access token. Concurrent callers share one request.
function refreshAccessToken(): Promise<string> {
  if (!refreshPromise) {
    refreshPromise = (async () => {
      const refreshToken = safariStorage.getItem('refresh_token')
      if (!refreshToken) {
        throw new Error('No refresh token')
      }

      const response = await axios.post(`${API_BASE_URL}/api/v1/auth/refresh`, {
        refresh_token: refreshToken,
      }).catch((error) => {
        assertSameSession(refreshToken)
        throw error
      })
      // Signing out must win over a refresh that was already on its way
      assertSameSession(refreshToken)

      const { access_token, refresh_token } = response.data
      safariStorage.setItem('access_token', access_token)
      // The server issues a new refresh token on every refresh; keep it
      if (refresh_token) {
        safariStorage.setItem('refresh_token', refresh_token)
      }
      return access_token as string
    })().finally(() => {
      refreshPromise = null
    })
  }
  return refreshPromise
}

// Response interceptor: on 401, refresh the access token once and retry
api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config
    const url: string = originalRequest?.url || ''

    const canRefresh =
      error.response?.status === 401 &&
      originalRequest &&
      !originalRequest._retry &&
      !NO_REFRESH_PATHS.some((path) => url.includes(path))

    if (!canRefresh) {
      return Promise.reject(error)
    }

    originalRequest._retry = true

    try {
      const accessToken = await refreshAccessToken()
      originalRequest.headers.Authorization = `Bearer ${accessToken}`
      return api(originalRequest)
    } catch (refreshError: any) {
      // Leave the new session alone, and do not repeat the request in its name
      if (refreshError instanceof SessionReplacedError) {
        return Promise.reject(refreshError)
      }
      // Sign out only when the refresh token is missing or rejected. A network
      // error or a server restart must not throw away a valid session.
      const refreshStatus = refreshError?.response?.status
      const sessionIsGone = !refreshError?.isAxiosError || (refreshStatus >= 400 && refreshStatus < 500)
      if (sessionIsGone) {
        clearTokens()
        if (window.location.pathname !== '/login') {
          window.location.href = '/login'
        }
        return Promise.reject(error)
      }
      // The refresh could not be completed. Report that failure, not the 401,
      // so callers do not treat a still-valid session as rejected.
      return Promise.reject(refreshError)
    }
  }
)

// DRLZ API functions
export const drlzApi = {
  searchMedications: async (query: string, limit: number = 20) => {
    const response = await api.get('/drlz/search-drlz', {
      params: { query, limit }
    })
    return response.data
  },

  getStatistics: async () => {
    const response = await api.get('/drlz/drlz-stats')
    return response.data
  }
}

// Medication API helpers (barcode scanning / quantity adjustments)
export const medicationApi = {
  // Look up a medication in a household by scanned barcode
  lookupByBarcode: async (householdId: number, barcode: string) => {
    const response = await api.get(`/households/${householdId}/medications/lookup`, {
      params: { barcode },
    })
    return response.data as {
      found: boolean
      barcode: string
      medication: import('../types').Medication | null
    }
  },

  // Increase quantity of an existing medication
  increment: async (householdId: number, medicationId: number, amount: number = 1) => {
    const response = await api.post(
      `/households/${householdId}/medications/${medicationId}/increment`,
      null,
      { params: { amount } }
    )
    return response.data
  },

  // Decrease quantity of an existing medication
  decrement: async (householdId: number, medicationId: number, amount: number = 1) => {
    const response = await api.post(
      `/households/${householdId}/medications/${medicationId}/decrement`,
      null,
      { params: { amount } }
    )
    return response.data
  },

  // Attach a scanned barcode to an existing medication
  setBarcode: async (householdId: number, medicationId: number, barcode: string) => {
    const response = await api.patch(
      `/households/${householdId}/medications/${medicationId}`,
      { barcode }
    )
    return response.data
  },
}

// Auth API - alias for the main api instance with authentication
export const authApi = api

export default api
