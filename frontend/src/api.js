// API base: same origin (/api on the same Vercel deployment) unless VITE_API_URL points at a separate backend.
export const API_BASE = (import.meta.env.VITE_API_URL || "").replace(/\/+$/, "");
export const AUTH_EXPIRED_EVENT = "auth:expired";

export function apiUrl(path) {
  return /^https?:\/\//.test(path) ? path : `${API_BASE}${path}`;
}

/** Tell the app the session is gone (401 on a protected call), so it signs the user out. */
export function notifyAuthExpired(path) {
  if (!/\/api\/auth\/(login|register|google|me)\b/.test(path)) {
    window.dispatchEvent(new CustomEvent(AUTH_EXPIRED_EVENT));
  }
}

export async function request(path, options = {}) {
  const response = await fetch(apiUrl(path), {
    credentials: "include",
    headers: { "Content-Type": "application/json", ...options.headers },
    ...options,
  });

  if (!response.ok) {
    if (response.status === 401) notifyAuthExpired(path);
    const body = await response.json().catch(() => ({}));
    const detail = Array.isArray(body.detail)
      ? body.detail.map((item) => item.msg).join(". ")
      : body.detail;
    throw new Error(detail || "Something went wrong. Please try again.");
  }

  return response.status === 204 ? null : response.json();
}

/** Parse a text/event-stream body. Calls onEvent({event, data, id}) per frame; resolves when the stream ends. */
export async function readEventStream(response, onEvent, signal) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      if (signal?.aborted) break;
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let split;
      while ((split = buffer.search(/\r?\n\r?\n/)) !== -1) {
        const frame = buffer.slice(0, split);
        buffer = buffer.slice(split).replace(/^\r?\n\r?\n/, "");
        const item = { event: "message", data: "", id: null };
        for (const line of frame.split(/\r?\n/)) {
          if (!line || line.startsWith(":")) continue; // heartbeat comment
          const colon = line.indexOf(":");
          const field = colon === -1 ? line : line.slice(0, colon);
          const text = colon === -1 ? "" : line.slice(colon + 1).replace(/^ /, "");
          if (field === "event") item.event = text;
          else if (field === "data") item.data += (item.data ? "\n" : "") + text;
          else if (field === "id") item.id = text;
        }
        if (item.data || item.event !== "message") onEvent(item);
      }
    }
  } finally {
    reader.releaseLock?.();
  }
}
