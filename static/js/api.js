// Cookie-first HTTP client with CSRF header & short-lived WebSocket ticket fetcher

export async function apiRequest(path, options = {}) {
  const headers = {
    "Content-Type": "application/json",
    "X-Requested-With": "NightDesk",
    ...(options.headers || {}),
  };
  const res = await fetch(path, {
    credentials: "same-origin",
    ...options,
    headers,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.detail || "请求失败");
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

export async function fetchWsTicket() {
  const data = await apiRequest("/api/ws-ticket", { method: "POST" });
  return data.ticket;
}
