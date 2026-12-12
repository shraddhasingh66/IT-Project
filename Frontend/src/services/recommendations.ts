import {
  RecommendedProduct,
  RecommendationResponse,
  TrackViewResponse,
} from '../types';

const API_BASE = '/api/recommendations';
const REQUEST_TIMEOUT_MS = 8000;
const STRICT_MODE_TRACK_GUARD_MS = 5000;

const recentTrackTimestamps = new Map<number, number>();

function getCsrfToken(): string | null {
  if (typeof document === 'undefined') return null;
  const match = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : null;
}

async function fetchWithTimeout(
  url: string,
  init: RequestInit = {},
  externalSignal?: AbortSignal
): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) {
      clearTimeout(timer);
      controller.abort();
    } else {
      externalSignal.addEventListener('abort', onExternalAbort, { once: true });
    }
  }

  try {
    const csrf = getCsrfToken();
    const headers = new Headers(init.headers || {});
    headers.set('X-Requested-With', 'XMLHttpRequest');
    if (csrf) {
      headers.set('X-CSRF-Token', csrf);
    }
    return await fetch(url, {
      ...init,
      headers,
      credentials: 'include',
      signal: controller.signal,
    });
  } finally {
    clearTimeout(timer);
    if (externalSignal) {
      externalSignal.removeEventListener('abort', onExternalAbort);
    }
  }
}

function emptyRecommendationResponse(strategy: string): RecommendationResponse {
  return {
    success: false,
    strategy,
    count: 0,
    recommendations: [],
  };
}

export function parseRecommendationResponse(
  raw: unknown,
  strategy: string
): RecommendationResponse {
  if (!raw || typeof raw !== 'object') {
    return emptyRecommendationResponse(strategy);
  }
  const obj = raw as Record<string, unknown>;
  const recs = Array.isArray(obj.recommendations)
    ? (obj.recommendations.filter(
        (item): item is RecommendedProduct =>
          Boolean(item && typeof item === 'object' && typeof (item as any).id === 'number')
      ))
    : [];

  return {
    success: Boolean(obj.success),
    strategy: typeof obj.strategy === 'string' ? obj.strategy : strategy,
    count: recs.length,
    recommendations: recs,
    personalized: typeof obj.personalized === 'boolean' ? obj.personalized : undefined,
    cold_start: typeof obj.cold_start === 'boolean' ? obj.cold_start : undefined,
  };
}

async function getRecommendations(
  path: string,
  strategy: string,
  signal?: AbortSignal
): Promise<RecommendationResponse> {
  try {
    const res = await fetchWithTimeout(`${API_BASE}${path}`, { method: 'GET' }, signal);
    if (!res.ok) {
      return emptyRecommendationResponse(strategy);
    }
    const json = await res.json().catch(() => null);
    return parseRecommendationResponse(json, strategy);
  } catch {
    return emptyRecommendationResponse(strategy);
  }
}

export function deduplicateAcrossShelves(
  candidates: RecommendedProduct[],
  alreadyShownIds: Set<number>,
  maxItems: number
): RecommendedProduct[] {
  const result: RecommendedProduct[] = [];
  for (const item of candidates) {
    if (alreadyShownIds.has(item.id)) continue;
    alreadyShownIds.add(item.id);
    result.push(item);
    if (result.length >= maxItems) break;
  }
  return result;
}

export function filterCartRecommendations(
  candidates: RecommendedProduct[],
  cartProductIds: Set<number>,
  maxItems: number = 3
): RecommendedProduct[] {
  const seen = new Set<number>();
  const result: RecommendedProduct[] = [];
  for (const item of candidates) {
    if (cartProductIds.has(item.id) || seen.has(item.id)) continue;
    seen.add(item.id);
    result.push(item);
    if (result.length >= maxItems) break;
  }
  return result;
}

export const recommendationsApi = {
  async trackView(productId: number): Promise<TrackViewResponse> {
    if (!Number.isInteger(productId) || productId <= 0) {
      return { success: false, recorded: false };
    }
    const now = Date.now();
    const lastSent = recentTrackTimestamps.get(productId);
    if (lastSent && now - lastSent < STRICT_MODE_TRACK_GUARD_MS) {
      return { success: true, recorded: false, deduplicated: true };
    }
    recentTrackTimestamps.set(productId, now);

    try {
      const res = await fetchWithTimeout(`${API_BASE}/track-view`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ product_id: productId }),
      });
      if (!res.ok) {
        return { success: false, recorded: false };
      }
      const data = await res.json().catch(() => null);
      if (!data || typeof data !== 'object') {
        return { success: false, recorded: false };
      }
      return {
        success: Boolean(data.success),
        recorded: Boolean(data.recorded),
        deduplicated: Boolean(data.deduplicated),
      };
    } catch {
      return { success: false, recorded: false };
    }
  },

  getRelated(productId: number, limit = 4, signal?: AbortSignal) {
    return getRecommendations(`/related/${productId}?limit=${limit}`, 'related', signal);
  },

  getRecentlyViewed(limit = 4, signal?: AbortSignal) {
    return getRecommendations(`/recently-viewed?limit=${limit}`, 'recently_viewed', signal);
  },

  getTrending(limit = 4, signal?: AbortSignal) {
    return getRecommendations(`/trending?limit=${limit}`, 'trending', signal);
  },

  getPopular(limit = 4, signal?: AbortSignal) {
    return getRecommendations(`/popular?limit=${limit}`, 'popular', signal);
  },

  getCategory(categoryId: number, excludeProductId?: number, limit = 4, signal?: AbortSignal) {
    const excl = excludeProductId ? `&exclude_product_id=${excludeProductId}` : '';
    return getRecommendations(`/category/${categoryId}?limit=${limit}${excl}`, 'category', signal);
  },

  getFrequentlyBoughtTogether(productId: number, limit = 4, signal?: AbortSignal) {
    return getRecommendations(
      `/frequently-bought-together/${productId}?limit=${limit}`,
      'frequently_bought_together',
      signal
    );
  },

  getPersonalized(limit = 4, signal?: AbortSignal) {
    return getRecommendations(`/personalized?limit=${limit}`, 'personalized', signal);
  },
};
