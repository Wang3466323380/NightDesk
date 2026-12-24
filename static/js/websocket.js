// Resilient WebSocket client with short-lived tickets, exponential backoff + jitter,
// RTT clock sync, and HTTP auth/permission disambiguation on handshake rejection.

import { apiRequest, fetchWsTicket } from "./api.js";

export class RoomSocketClient {
  constructor({ onEvent, onStatusChange, onAuthLost, onRoomForbidden, onRoomMissing }) {
    this.onEvent = onEvent;
    this.onStatusChange = onStatusChange;
    this.onAuthLost = onAuthLost;
    this.onRoomForbidden = onRoomForbidden;
    this.onRoomMissing = onRoomMissing;

    this.ws = null;
    this.roomId = null;
    this.pingTimer = null;
    this.reconnectTimer = null;
    this.backoffAttempt = 0;
    this.intentionallyClosed = false;
    this.wasOpened = false;
  }

  async connect(roomId) {
    this.roomId = roomId;
    this.intentionallyClosed = false;
    this._clearTimers();
    if (this.ws) {
      this.ws.onclose = null;
      this.ws.onerror = null;
      this.ws.close();
      this.ws = null;
    }

    let ticket = "";
    try {
      ticket = await fetchWsTicket();
    } catch (err) {
      if (err.status === 401) {
        if (this.onAuthLost) this.onAuthLost();
        return;
      }
      this._scheduleReconnect();
      return;
    }

    const proto = location.protocol === "https:" ? "wss" : "ws";
    const url = `${proto}://${location.host}/ws/${encodeURIComponent(roomId)}?ticket=${encodeURIComponent(ticket)}`;
    this.wasOpened = false;
    const ws = new WebSocket(url);
    this.ws = ws;
    if (this.onStatusChange) this.onStatusChange("connecting");

    ws.onopen = () => {
      this.wasOpened = true;
      this.backoffAttempt = 0;
      if (this.onStatusChange) this.onStatusChange("open");
      this.send({ type: "ping", client_ts: Date.now() });
      this.pingTimer = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "ping", client_ts: Date.now() }));
        }
      }, 25000);
    };

    ws.onmessage = (evt) => {
      let data;
      try { data = JSON.parse(evt.data); } catch (_) { return; }
      if (data.type === "pong") {
        if (data.client_ts && data.server_time && window.cyberAudio) {
          const rtt = Math.max(0, Date.now() - Number(data.client_ts));
          window.cyberAudio.updateClockSync(data.server_time, rtt);
        }
        return;
      }
      if (this.onEvent) this.onEvent(data);
    };

    ws.onclose = async (evt) => {
      this._clearTimers();
      if (this.intentionallyClosed) return;
      if (this.onStatusChange) this.onStatusChange("closed");

      if (evt.code === 4001) {
        // Replaced by newer tab: do NOT auto-reconnect!
        if (this.onStatusChange) this.onStatusChange("replaced");
        return;
      }
      if (evt.code === 4401) {
        if (this.onAuthLost) this.onAuthLost();
        return;
      }
      if (evt.code === 4403) {
        if (this.onRoomForbidden) this.onRoomForbidden(roomId);
        return;
      }
      if (evt.code === 4404) {
        if (this.onRoomMissing) this.onRoomMissing(roomId);
        return;
      }

      // If handshake was rejected before opening, check HTTP to separate auth/permission from network error
      if (!this.wasOpened) {
        try {
          await apiRequest("/api/me");
          const rinfo = await apiRequest(`/api/rooms/${encodeURIComponent(roomId)}/info`);
          if (rinfo.room && rinfo.room.has_password && !rinfo.room.unlocked) {
            if (this.onRoomForbidden) this.onRoomForbidden(roomId);
            return;
          }
        } catch (err) {
          if (err.status === 401) {
            if (this.onAuthLost) this.onAuthLost();
            return;
          }
          if (err.status === 404) {
            if (this.onRoomMissing) this.onRoomMissing(roomId);
            return;
          }
          // Network failure: preserve identity & backoff reconnect!
        }
      }

      this._scheduleReconnect();
    };
  }

  disconnect() {
    this.intentionallyClosed = true;
    this._clearTimers();
    if (this.ws) {
      this.ws.onclose = null;
      this.ws.close();
      this.ws = null;
    }
  }

  isOpen() {
    return Boolean(this.ws && this.ws.readyState === WebSocket.OPEN);
  }

  send(payload) {
    if (this.isOpen()) {
      this.ws.send(JSON.stringify(payload));
      return true;
    }
    return false;
  }

  _clearTimers() {
    if (this.pingTimer) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }

  _scheduleReconnect() {
    if (this.intentionallyClosed || !this.roomId) return;
    const baseSec = Math.min(30, Math.pow(2, this.backoffAttempt));
    this.backoffAttempt += 1;
    const jitter = Math.random() * 0.4 * baseSec;
    const delayMs = Math.round((baseSec + jitter) * 1000);
    this.reconnectTimer = setTimeout(() => {
      if (!this.intentionallyClosed && this.roomId) {
        this.connect(this.roomId);
      }
    }, delayMs);
  }
}
