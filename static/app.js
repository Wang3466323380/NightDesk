(() => {
  const TOKEN_KEY = "nightdesk_token";
  const ROOM_KEY = "nightdesk_room";

  const urlRoomParam = new URLSearchParams(location.search).get("room");

  const state = {
    token: localStorage.getItem(TOKEN_KEY) || "",
    user: null,
    rooms: [],
    presets: [],
    currentRoomId: urlRoomParam || localStorage.getItem(ROOM_KEY) || "midnight",
    currentRoomMeta: null,
    pendingUnlockRoomId: null,
    members: [],
    music: null,
    leaderboard: { today: [], all_time: [], artists: [] },
    lbMode: "today",
    stageMode: "desks", // desks | pixels
    pixelBoard: null,
    lastCooldownToastTs: 0,
    ws: null,
    wsPingTimer: null,
    reconnectTimer: null,
    danmakuEnabled: true,
    danmakuColor: "#FFFFFF",
    danmakuLane: 0,
    authMode: "login",
    regAvatar: "cat",
    editAvatar: "cat",
    // Local Pomodoro timer state
    timerSelectedMin: 25,
    timerSelectedMode: "focusing",
    timerRunning: false,
    timerEndTs: null,
    timerTickHandle: null,
  };

  const $ = (id) => document.getElementById(id);

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(msg) {
    const el = document.createElement("div");
    el.className = "toast";
    el.textContent = msg;
    $("toast-container").appendChild(el);
    setTimeout(() => el.remove(), 3200);
  }

  async function copyToClipboard(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_) {}
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      return ok;
    } catch (_) {
      return false;
    }
  }

  function buildRoomInviteUrl(roomId) {
    return `${location.origin}/?room=${encodeURIComponent(roomId)}`;
  }

  async function api(path, options = {}) {
    const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
    const res = await fetch(path, { ...options, headers });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || "请求失败");
    }
    return data;
  }

  function formatMMSS(totalSec) {
    const s = Math.max(0, Math.floor(totalSec));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  }

  // Clock updater
  function updateClock() {
    const now = new Date();
    $("live-clock").textContent = now.toLocaleTimeString("zh-CN", { hour12: false });
  }
  setInterval(updateClock, 1000);
  updateClock();

  // Avatar Picker Renderer
  function renderAvatarPicker(containerId, selectedKey, onSelect) {
    const box = $(containerId);
    box.innerHTML = Object.entries(window.AVATARS)
      .map(([key, av]) => {
        const cls = key === selectedKey ? "avatar-option selected" : "avatar-option";
        return `<div class="${cls}" data-av="${key}" title="${av.name}">${window.renderAvatar(key, "sm")}</div>`;
      })
      .join("");
    box.querySelectorAll(".avatar-option").forEach((el) => {
      el.onclick = () => {
        onSelect(el.dataset.av);
        renderAvatarPicker(containerId, el.dataset.av, onSelect);
      };
    });
  }

  // Auth Modal Logic
  function setAuthMode(mode) {
    state.authMode = mode;
    $("tab-login").classList.toggle("active", mode === "login");
    $("tab-register").classList.toggle("active", mode === "register");
    $("register-extra").classList.toggle("hidden", mode !== "register");
    $("btn-auth-submit").textContent = mode === "login" ? "进入自习室 →" : "注册并入座 →";
    $("auth-error").textContent = "";
  }

  $("tab-login").onclick = () => setAuthMode("login");
  $("tab-register").onclick = () => setAuthMode("register");
  $("btn-open-auth").onclick = () => $("auth-modal").classList.remove("hidden");

  async function submitAuth() {
    const username = $("auth-username").value.trim();
    const password = $("auth-password").value;
    $("auth-error").textContent = "";
    if (!username || !password) {
      $("auth-error").textContent = "请填写用户名和密码";
      return;
    }
    try {
      let data;
      if (state.authMode === "login") {
        data = await api("/api/login", { method: "POST", body: JSON.stringify({ username, password }) });
      } else {
        data = await api("/api/register", {
          method: "POST",
          body: JSON.stringify({
            username,
            password,
            nickname: $("auth-nickname").value.trim() || username,
            bio: $("auth-bio").value.trim() || "今天也要好好专注！",
            avatar: state.regAvatar,
          }),
        });
      }
      state.token = data.token;
      state.user = data.user;
      localStorage.setItem(TOKEN_KEY, state.token);
      $("auth-modal").classList.add("hidden");
      updateUserChip();
      await loadRooms();
      await attemptEnterRoom(state.currentRoomId);
      loadMyStats();
      showToast(`欢迎入座，${state.user.nickname}！`);
    } catch (err) {
      $("auth-error").textContent = err.message;
    }
  }

  $("btn-auth-submit").onclick = submitAuth;
  $("auth-password").addEventListener("keydown", (e) => {
    if (e.key === "Enter") submitAuth();
  });

  function updateUserChip() {
    if (!state.user) {
      $("user-chip").classList.add("hidden");
      $("btn-open-auth").classList.remove("hidden");
      $("btn-open-admin").classList.add("hidden");
      return;
    }
    $("user-chip").classList.remove("hidden");
    $("btn-open-auth").classList.add("hidden");
    $("btn-open-admin").classList.toggle("hidden", !state.user.is_admin);
    $("user-chip-avatar").innerHTML = window.renderAvatar(state.user.avatar, "sm");
    $("user-chip-name").textContent = state.user.nickname;
    $("user-chip-level").textContent = `Lv.${state.user.level_info.level} ${state.user.level_info.title}`;
    $("paint-charge-count").textContent = state.user.paint_charges ?? 0;
    const bc = state.user.brush_color || "#F5B759";
    if ($("my-brush-swatch")) $("my-brush-swatch").style.background = bc;
    if ($("my-brush-hex")) $("my-brush-hex").textContent = bc;
    if (state.pixelBoard) state.pixelBoard.setOwner(state.user.id, bc);
  }

  // Profile Modal
  $("user-chip").onclick = () => {
    if (!state.user) return;
    $("edit-nickname").value = state.user.nickname;
    $("edit-bio").value = state.user.bio;
    state.editAvatar = state.user.avatar;
    renderAvatarPicker("edit-avatar-picker", state.editAvatar, (k) => (state.editAvatar = k));
    $("profile-error").textContent = "";
    $("profile-modal").classList.remove("hidden");
  };
  $("btn-close-profile").onclick = () => $("profile-modal").classList.add("hidden");

  $("btn-save-profile").onclick = async () => {
    try {
      const data = await api("/api/me", {
        method: "PUT",
        body: JSON.stringify({
          nickname: $("edit-nickname").value.trim(),
          bio: $("edit-bio").value.trim(),
          avatar: state.editAvatar,
        }),
      });
      state.user = data.user;
      updateUserChip();
      loadMyStats();
      $("profile-modal").classList.add("hidden");
      showToast("✨ 人设资料已更新！");
    } catch (err) {
      $("profile-error").textContent = err.message;
    }
  };

  $("btn-logout").onclick = async () => {
    try { await api("/api/logout", { method: "POST" }); } catch (_) {}
    localStorage.removeItem(TOKEN_KEY);
    state.token = "";
    state.user = null;
    if (state.ws) state.ws.close();
    $("profile-modal").classList.add("hidden");
    updateUserChip();
    $("auth-modal").classList.remove("hidden");
  };

  // Rooms List & Creation
  async function loadRooms() {
    try {
      const data = await api("/api/rooms");
      state.rooms = data.rooms || [];
      state.presets = data.presets || [];
      renderRoomPills();
      renderPresetTracks();
    } catch (_) {}
  }

  function renderRoomPills() {
    const box = $("room-pills");
    const list = [...state.rooms];
    if (
      state.currentRoomMeta &&
      state.currentRoomMeta.is_hidden &&
      !list.some((r) => r.id === state.currentRoomMeta.id)
    ) {
      list.push({
        ...state.currentRoomMeta,
        online_count: state.members.length,
      });
    }
    const pills = list
      .map((r) => {
        const active = r.id === state.currentRoomId ? "active" : "";
        const lockIcon = r.has_password ? "🔒 " : "";
        const hiddenIcon = r.is_hidden ? "👁️ " : "";
        return `
          <button class="room-pill ${active}" data-room="${esc(r.id)}">
            <span class="pill-dot"></span>
            <span>${hiddenIcon}${lockIcon}${esc(r.name)}</span>
            <span style="opacity:0.7;font-size:11px;">(${r.online_count})</span>
          </button>`;
      })
      .join("");
    box.innerHTML =
      pills +
      `<button class="room-pill create-btn" id="btn-open-join-link">🚪 链接进房</button>` +
      `<button class="room-pill create-btn" id="btn-create-room">+ 新建房间</button>`;

    box.querySelectorAll("[data-room]").forEach((btn) => {
      btn.onclick = () => {
        const rid = btn.dataset.room;
        if (rid !== state.currentRoomId) {
          attemptEnterRoom(rid);
        }
      };
    });
    const joinLinkBtn = $("btn-open-join-link");
    if (joinLinkBtn) {
      joinLinkBtn.onclick = () => {
        if (!state.user) return $("auth-modal").classList.remove("hidden");
        $("join-link-input").value = "";
        $("join-link-error").textContent = "";
        $("join-link-modal").classList.remove("hidden");
        setTimeout(() => $("join-link-input").focus(), 50);
      };
    }
    const createBtn = $("btn-create-room");
    if (createBtn) {
      createBtn.onclick = () => {
        if (!state.user) return $("auth-modal").classList.remove("hidden");
        $("room-error").textContent = "";
        $("room-modal").classList.remove("hidden");
      };
    }
  }

  async function attemptEnterRoom(roomId) {
    if (!state.token) {
      state.currentRoomId = roomId;
      $("auth-modal").classList.remove("hidden");
      return;
    }
    try {
      const info = await api(`/api/rooms/${encodeURIComponent(roomId)}/info`);
      const room = info.room;
      if (room.has_password && !room.unlocked) {
        state.pendingUnlockRoomId = room.id;
        $("unlock-room-name").textContent = `房间「${room.name}」已开启密码保护，请输入密码加入：`;
        $("unlock-password-input").value = "";
        $("unlock-error").textContent = "";
        $("unlock-modal").classList.remove("hidden");
        setTimeout(() => $("unlock-password-input").focus(), 50);
        return;
      }
      state.currentRoomId = room.id;
      state.currentRoomMeta = room;
      localStorage.setItem(ROOM_KEY, room.id);
      history.replaceState(null, "", `/?room=${encodeURIComponent(room.id)}`);
      renderRoomPills();
      connectRoom(room.id);
    } catch (err) {
      showToast(err.message || "无法进入该房间，已为你切回默认房");
      if (roomId !== "midnight") {
        await attemptEnterRoom("midnight");
      }
    }
  }

  $("btn-close-unlock").onclick = () => {
    $("unlock-modal").classList.add("hidden");
    state.pendingUnlockRoomId = null;
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
      attemptEnterRoom("midnight");
    }
  };

  async function submitUnlockRoom() {
    const rid = state.pendingUnlockRoomId;
    const pwd = $("unlock-password-input").value.trim();
    if (!rid || !pwd) {
      $("unlock-error").textContent = "请输入密码";
      return;
    }
    try {
      await api(`/api/rooms/${encodeURIComponent(rid)}/unlock`, {
        method: "POST",
        body: JSON.stringify({ password: pwd }),
      });
      $("unlock-modal").classList.add("hidden");
      state.pendingUnlockRoomId = null;
      await loadRooms();
      await attemptEnterRoom(rid);
      showToast("🔓 密码验证通过，欢迎入座！");
    } catch (err) {
      $("unlock-error").textContent = err.message;
    }
  }
  $("btn-submit-unlock").onclick = submitUnlockRoom;
  $("unlock-password-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") submitUnlockRoom();
  });

  // Join by Link / Room ID Logic
  function extractRoomIdFromInput(raw) {
    const text = String(raw || "").trim();
    if (!text) return "";
    // Match ?room=xxx or &room=xxx anywhere inside pasted URL or full invite message
    const match = text.match(/[?&]room=([A-Za-z0-9_-]{2,40})/);
    if (match) return match[1];
    // Match standalone room_xxxxxxxx token inside pasted message
    const tokenMatch = text.match(/\b(room_[A-Za-z0-9_-]{4,24}|midnight|lofi|finals)\b/);
    if (tokenMatch) return tokenMatch[1];
    // Direct plain room id
    if (/^[A-Za-z0-9_-]{2,40}$/.test(text)) return text;
    return "";
  }

  $("btn-close-join-link").onclick = () => $("join-link-modal").classList.add("hidden");
  $("btn-paste-join-link").onclick = async () => {
    try {
      if (navigator.clipboard && navigator.clipboard.readText) {
        const txt = await navigator.clipboard.readText();
        if (txt) {
          $("join-link-input").value = txt;
          $("join-link-error").textContent = "";
          return;
        }
      }
      showToast("请直接在输入框内长按粘贴（或按 Ctrl+V）");
    } catch (_) {
      showToast("请直接在输入框内长按粘贴（或按 Ctrl+V）");
    }
  };

  async function submitJoinByLink() {
    const raw = $("join-link-input").value;
    const rid = extractRoomIdFromInput(raw);
    if (!rid) {
      $("join-link-error").textContent = "未识别到有效的房间链接或房号，请确认粘贴完整内容";
      return;
    }
    $("join-link-error").textContent = "";
    try {
      await api(`/api/rooms/${encodeURIComponent(rid)}/info`);
      $("join-link-modal").classList.add("hidden");
      await attemptEnterRoom(rid);
    } catch (err) {
      $("join-link-error").textContent = err.message || "找不到这个房间，可能已被删除";
    }
  }

  $("btn-submit-join-link").onclick = submitJoinByLink;
  $("join-link-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") submitJoinByLink();
  });

  // Invite Modal Logic
  function openInviteModal(roomId = state.currentRoomId, roomMeta = state.currentRoomMeta) {
    const url = buildRoomInviteUrl(roomId);
    const name = roomMeta ? roomMeta.name : $("room-title").textContent;
    const tags = [];
    if (roomMeta && roomMeta.is_hidden) tags.push("👁️ 隐藏房间（仅凭此链接可见）");
    if (roomMeta && roomMeta.has_password) tags.push("🔒 密码保护（别忘了把密码也发给好友）");
    $("invite-room-meta").textContent = `当前房间：${name}${tags.length ? " · " + tags.join(" · ") : ""}`;
    $("invite-link-input").value = url;
    if ($("invite-roomid-input")) $("invite-roomid-input").value = roomId;
    $("invite-modal").classList.remove("hidden");
    $("invite-link-input").select();
  }

  $("btn-invite-friend").onclick = () => openInviteModal();
  $("btn-close-invite").onclick = () => $("invite-modal").classList.add("hidden");
  $("btn-copy-link").onclick = async () => {
    const ok = await copyToClipboard($("invite-link-input").value);
    showToast(ok ? "✅ 房间直达链接已复制到剪贴板！" : "复制失败，请长按输入框手动复制");
  };
  $("btn-copy-invite-text").onclick = async () => {
    const url = $("invite-link-input").value;
    const name = state.currentRoomMeta ? state.currentRoomMeta.name : "夜航自习室";
    const text = `🌙 快来「${name}」一起赛博自习、同步听歌、共创像素画！点此打开或复制本段到客户端「🚪 链接进房」直达：${url}`;
    const ok = await copyToClipboard(text);
    showToast(ok ? "💌 邀请文案已复制，快发给好友吧！" : "复制失败，请手动复制链接");
  };

  // Admin Dashboard Modal
  async function loadAdminDashboard() {
    const box = $("admin-content");
    box.innerHTML = `<div style="text-align:center;color:var(--text-muted);padding:20px;">加载中...</div>`;
    try {
      const data = await api("/api/admin/overview");
      const roomsHtml = data.rooms
        .map((r) => `
          <div class="admin-item">
            <div style="min-width:0;flex:1;">
              <div style="font-size:14px;font-weight:700;display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <span>${esc(r.name)}</span>
                ${r.is_hidden ? '<span class="room-badge hidden-tag">👁️ 隐藏房</span>' : ""}
                ${r.has_password ? '<span class="room-badge lock-tag">🔒 密码房</span>' : ""}
              </div>
              <div style="font-size:11px;color:var(--text-muted);margin-top:3px;">
                创建者：${esc(r.creator_name)} · 在线 ${r.online_count} 人 · 像素 ${r.pixel_count} 格 · ${esc(r.created_at)}
              </div>
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;">
              <button class="btn btn-sm btn-primary" data-admin-enter="${esc(r.id)}">进入</button>
              <button class="btn btn-sm" data-admin-copy="${esc(r.id)}">🔗 复制链接</button>
              ${r.is_default ? "" : `<button class="btn btn-sm btn-danger" data-admin-del="${esc(r.id)}" data-admin-name="${esc(r.name)}">删除</button>`}
            </div>
          </div>
        `)
        .join("");

      const usersHtml = data.users
        .map((u) => `
          <div class="admin-item" style="padding:8px 10px;">
            <div style="display:flex;align-items:center;gap:8px;">
              ${window.renderAvatar(u.avatar, "sm")}
              <div>
                <div style="font-size:13px;font-weight:600;display:flex;align-items:center;gap:6px;">
                  <span class="brush-dot-sm" style="background:${esc(u.brush_color || '#F5B759')}"></span>
                  <span>${esc(u.nickname)}</span>
                  <span style="font-size:11px;color:var(--text-muted);">(@${esc(u.username)})</span>
                  ${u.is_admin ? '<span class="room-badge">管理员</span>' : ""}
                </div>
                <div style="font-size:11px;color:var(--text-muted);">专注 ${u.total_focus_minutes}m · 像素 ${u.pixels_placed} 格 · 注册于 ${esc(u.created_at)}</div>
              </div>
            </div>
          </div>
        `)
        .join("");

      box.innerHTML = `
        <div style="font-size:13px;font-weight:700;">🚪 全部房间（共 ${data.rooms.length} 间，含所有隐藏房）</div>
        <div style="display:flex;flex-direction:column;gap:8px;">${roomsHtml}</div>
        <div style="font-size:13px;font-weight:700;margin-top:4px;">👥 全部注册成员（共 ${data.users.length} 人）</div>
        <div style="display:flex;flex-direction:column;gap:6px;max-height:220px;overflow-y:auto;">${usersHtml}</div>
      `;

      box.querySelectorAll("[data-admin-enter]").forEach((btn) => {
        btn.onclick = () => {
          $("admin-modal").classList.add("hidden");
          attemptEnterRoom(btn.dataset.adminEnter);
        };
      });
      box.querySelectorAll("[data-admin-copy]").forEach((btn) => {
        btn.onclick = async () => {
          const ok = await copyToClipboard(buildRoomInviteUrl(btn.dataset.adminCopy));
          showToast(ok ? "✅ 该房间直达链接已复制！" : "复制失败");
        };
      });
      box.querySelectorAll("[data-admin-del]").forEach((btn) => {
        btn.onclick = async () => {
          if (!confirm(`确定删除房间「${btn.dataset.adminName}」及其画板数据吗？`)) return;
          try {
            await api(`/api/admin/rooms/${encodeURIComponent(btn.dataset.adminDel)}`, { method: "DELETE" });
            showToast("🗑️ 房间已删除");
            await loadRooms();
            loadAdminDashboard();
          } catch (err) {
            showToast(err.message);
          }
        };
      });
    } catch (err) {
      box.innerHTML = `<div class="error-text">${esc(err.message)}</div>`;
    }
  }

  $("btn-open-admin").onclick = () => {
    $("admin-modal").classList.remove("hidden");
    loadAdminDashboard();
  };
  $("btn-close-admin").onclick = () => $("admin-modal").classList.add("hidden");

  $("btn-close-room").onclick = () => $("room-modal").classList.add("hidden");
  $("btn-submit-room").onclick = async () => {
    try {
      const isHidden = $("new-room-hidden").checked;
      const pwd = $("new-room-password").value.trim();
      const data = await api("/api/rooms", {
        method: "POST",
        body: JSON.stringify({
          name: $("new-room-name").value.trim(),
          description: $("new-room-desc").value.trim(),
          theme: $("new-room-theme").value,
          password: pwd,
          is_hidden: isHidden,
        }),
      });
      $("room-modal").classList.add("hidden");
      $("new-room-name").value = "";
      $("new-room-desc").value = "";
      $("new-room-password").value = "";
      $("new-room-hidden").checked = false;
      await loadRooms();
      await attemptEnterRoom(data.room.id);
      showToast(`🚪 已创建并进入「${data.room.name}」`);
      if (isHidden || pwd) {
        openInviteModal(data.room.id, data.room);
      }
    } catch (err) {
      $("room-error").textContent = err.message;
    }
  };

  // WebSocket Connection
  function connectRoom(roomId) {
    if (!state.token) return;
    if (state.reconnectTimer) clearTimeout(state.reconnectTimer);
    if (state.wsPingTimer) clearInterval(state.wsPingTimer);
    if (state.ws) {
      state.ws.onclose = null;
      state.ws.close();
    }

    const proto = location.protocol === "https:" ? "wss" : "ws";
    const wsUrl = `${proto}://${location.host}/ws/${encodeURIComponent(roomId)}?token=${encodeURIComponent(state.token)}`;
    const ws = new WebSocket(wsUrl);
    state.ws = ws;

    ws.onopen = () => {
      state.wsPingTimer = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "ping" }));
        }
      }, 25000);
      // Sync local active timer if still running
      if (state.timerRunning && state.timerEndTs) {
        const rem = Math.max(1, Math.round((state.timerEndTs - Date.now()) / 1000));
        ws.send(JSON.stringify({
          type: "status_update",
          status: state.timerSelectedMode,
          task: $("task-input").value.trim(),
          duration_min: state.timerSelectedMin,
          remaining_sec: rem,
        }));
      }
    };

    ws.onmessage = (evt) => {
      let data;
      try { data = JSON.parse(evt.data); } catch (_) { return; }
      handleWsEvent(data);
    };

    ws.onclose = (evt) => {
      if (state.wsPingTimer) clearInterval(state.wsPingTimer);
      if (evt.code === 4401) {
        localStorage.removeItem(TOKEN_KEY);
        state.token = "";
        state.user = null;
        updateUserChip();
        $("auth-modal").classList.remove("hidden");
        return;
      }
      if (evt.code === 4403) {
        attemptEnterRoom(roomId);
        return;
      }
      if (evt.code === 4404) {
        showToast("房间已不存在，已为你返回默认自习室");
        attemptEnterRoom("midnight");
        return;
      }
      if (evt.code === 4001) return; // Replaced by newer tab
      state.reconnectTimer = setTimeout(() => connectRoom(state.currentRoomId), 3000);
    };
  }

  function wsSend(payload) {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify(payload));
    }
  }

  function handleWsEvent(data) {
    if (data.type === "init") {
      applyRoomHeader(data.room);
      state.members = data.members || [];
      state.presets = data.presets || state.presets;
      state.music = data.music;
      state.leaderboard = data.leaderboard || state.leaderboard;
      renderDesks();
      renderMessages(data.messages || []);
      renderLeaderboard();
      renderPresetTracks();
      updateMusicUI(data.music, data.server_time);
      if (data.canvas && state.pixelBoard) {
        state.pixelBoard.init(data.canvas);
        updatePixelCountBadge();
      }
      loadRooms();
    } else if (data.type === "members_sync") {
      state.members = data.members || [];
      renderDesks();
      if (data.notice) showToast(data.notice);
      loadRooms();
    } else if (data.type === "pixel_update") {
      if (state.pixelBoard && data.pixel) {
        state.pixelBoard.applyPixel(data.pixel);
        updatePixelCountBadge();
      }
      if (state.user && data.user_id === state.user.id) {
        state.user.paint_charges = data.paint_charges;
        state.user.pixels_placed = data.pixels_placed;
        $("paint-charge-count").textContent = data.paint_charges;
      }
    } else if (data.type === "pixel_cooldown") {
      const now = Date.now();
      if (now - state.lastCooldownToastTs > 1200) {
        state.lastCooldownToastTs = now;
        showToast(`⏳ 无冷却颜料已用完，请稍等 ${data.retry_after}s（完成番茄钟可赚大量颜料！）`);
      }
    } else if (data.type === "pixel_error") {
      showToast(`🚫 ${data.detail}`);
    } else if (data.type === "new_message") {
      appendMessage(data.message);
      if (data.message.msg_type === "danmaku") {
        launchDanmaku(`${data.message.nickname}: ${data.message.content}`, data.message.color);
      }
    } else if (data.type === "focus_completed") {
      appendMessage(data.message);
      launchDanmaku(data.message.content, "#4ADE80");
      if (data.leaderboard) {
        state.leaderboard = data.leaderboard;
        renderLeaderboard();
      }
      if (state.user && data.user && data.user.id === state.user.id) {
        state.user = data.user;
        updateUserChip();
        loadMyStats();
      }
    } else if (data.type === "interaction") {
      const text = data.kind === "coffee" ? "☕ +1 咖啡" : "⚡ +1 加油";
      spawnDeskBurst(data.target_user_id, text);
      showToast(`${data.from_nickname} 给 ${data.target_nickname} 送了 ${data.kind === "coffee" ? "一杯咖啡 ☕" : "一个加油点赞 👍"}`);
    } else if (data.type === "music_sync") {
      state.music = data.music;
      updateMusicUI(data.music, data.server_time);
      showToast(`🎵 ${data.music.dj_nickname} 切换了房间音乐：${data.music.track_title}`);
    }
  }

  function applyRoomHeader(room) {
    if (!room) return;
    state.currentRoomMeta = room;
    let badges = "";
    if (room.is_hidden) badges += ` <span class="room-badge hidden-tag">👁️ 隐藏房</span>`;
    if (room.has_password) badges += ` <span class="room-badge lock-tag">🔒 密码房</span>`;
    $("room-title").innerHTML = `${esc(room.name)}${badges}`;
    $("room-desc").textContent = room.description;
    document.body.className = `theme-${room.theme || "night"}`;
    renderRoomPills();
  }

  // Desk Rendering: Dynamic seats (all online members + exactly 1 clickable invite seat, unlimited capacity)
  function renderDesks() {
    $("online-count-badge").textContent = `(${state.members.length})`;
    const grid = $("desk-grid");
    let html = "";
    const nowSec = Date.now() / 1000;

    for (const m of state.members) {
      const isSelf = state.user && m.user_id === state.user.id;
      const cardCls = ["desk-card", m.status === "focusing" ? "focusing" : "", isSelf ? "is-self" : ""].join(" ");
      let statusText = "☕ 在线摸鱼";
      if (m.status === "focusing") {
        const rem = m.timer_end_ts ? Math.max(0, m.timer_end_ts - nowSec) : 0;
        statusText = `🔥 专注中 · <span class="live-rem" data-end="${m.timer_end_ts || 0}">${formatMMSS(rem)}</span>`;
      } else if (m.status === "break") {
        const rem = m.timer_end_ts ? Math.max(0, m.timer_end_ts - nowSec) : 0;
        statusText = `💤 休息中 · <span class="live-rem" data-end="${m.timer_end_ts || 0}">${formatMMSS(rem)}</span>`;
      }

      html += `
        <div class="${cardCls}" data-uid="${m.user_id}">
          <div class="desk-top">
            ${window.renderAvatar(m.avatar)}
            <div class="desk-info">
              <div class="desk-name-row">
                <span class="brush-dot-sm" style="background:${esc(m.brush_color || '#F5B759')}" title="TA的专属像素画笔色"></span>
                <span class="desk-name">${esc(m.nickname)}${isSelf ? " (我)" : ""}</span>
                <span class="level-tag">Lv.${m.level_info.level}</span>
              </div>
              <div class="desk-bio" title="${esc(m.bio)}">${esc(m.bio)}</div>
            </div>
          </div>

          <div class="status-pill ${m.status}">
            <span>${statusText}</span>
          </div>

          <div class="desk-task">📌 ${esc(m.task || "准备开始今天的目标...")}</div>

          <div class="desk-footer">
            <span>今日 ${m.today_focus_minutes}m</span>
            <div class="desk-actions">
              <button class="micro-btn" data-interact="like" data-target="${m.user_id}" title="给TA点赞加油">👍 ${m.likes_received}</button>
              <button class="micro-btn" data-interact="coffee" data-target="${m.user_id}" title="请TA喝杯咖啡">☕ ${m.coffees_received}</button>
            </div>
          </div>
        </div>
      `;
    }

    // Always append exactly 1 clickable empty invite seat (grows automatically as more people join)
    html += `
      <div class="desk-card empty-seat" id="btn-empty-seat-invite" title="点击生成本房间邀请链接">
        <div style="font-size:24px;margin-bottom:6px;">🪑 +</div>
        <div style="font-weight:600;color:var(--text-main);">邀请好友入座</div>
        <div style="font-size:11px;margin-top:4px;">点击生成直达链接并复制</div>
      </div>
    `;
    grid.innerHTML = html;

    const inviteSeat = $("btn-empty-seat-invite");
    if (inviteSeat) {
      inviteSeat.onclick = () => openInviteModal();
    }

    grid.querySelectorAll("[data-interact]").forEach((btn) => {
      btn.onclick = () => {
        wsSend({
          type: "interact",
          kind: btn.dataset.interact,
          target_user_id: Number(btn.dataset.target),
        });
      };
    });
    renderRoomColorLegend();
  }

  function renderRoomColorLegend() {
    const box = $("room-color-legend");
    if (!box) return;
    box.innerHTML = state.members
      .map((m) => `
        <span class="legend-chip">
          <span class="brush-dot-sm" style="background:${esc(m.brush_color || '#F5B759')}"></span>
          <span>${esc(m.nickname)}</span>
        </span>
      `)
      .join("");
  }

  // Live tick for other members' countdown labels
  setInterval(() => {
    const nowSec = Date.now() / 1000;
    document.querySelectorAll(".live-rem").forEach((el) => {
      const end = Number(el.dataset.end || 0);
      if (end > 0) el.textContent = formatMMSS(Math.max(0, end - nowSec));
    });
  }, 1000);

  function spawnDeskBurst(targetUid, text) {
    const card = document.querySelector(`.desk-card[data-uid="${targetUid}"]`);
    if (!card) return;
    const burst = document.createElement("div");
    burst.className = "float-burst";
    burst.textContent = text;
    card.appendChild(burst);
    setTimeout(() => burst.remove(), 1350);
  }

  // Danmaku Engine
  $("btn-toggle-danmaku").onclick = () => {
    state.danmakuEnabled = !state.danmakuEnabled;
    $("btn-toggle-danmaku").textContent = state.danmakuEnabled ? "💬 弹幕: 开" : "🔕 弹幕: 关";
    if (!state.danmakuEnabled) $("danmaku-layer").innerHTML = "";
  };

  function launchDanmaku(text, color = "#FFFFFF") {
    if (!state.danmakuEnabled) return;
    const layer = $("danmaku-layer");
    const el = document.createElement("div");
    el.className = "danmaku-item";
    el.style.color = color;
    const lanes = 6;
    const topPct = 6 + (state.danmakuLane % lanes) * 14;
    state.danmakuLane += 1;
    el.style.top = `${topPct}%`;
    const duration = 9 + Math.random() * 4;
    el.style.animationDuration = `${duration}s`;
    el.textContent = text;
    layer.appendChild(el);
    setTimeout(() => el.remove(), (duration + 0.5) * 1000);
  }

  // Chat Rendering & Sending
  function renderMessages(list) {
    const box = $("chat-list");
    box.innerHTML = "";
    list.forEach((m) => appendMessage(m, false));
    box.scrollTop = box.scrollHeight;
  }

  function appendMessage(m, scroll = true) {
    const box = $("chat-list");
    const div = document.createElement("div");
    if (m.msg_type === "system") {
      div.className = "chat-msg system";
      div.textContent = m.content;
    } else {
      div.className = "chat-msg";
      const timeShort = (m.created_at || "").slice(11, 16);
      div.innerHTML = `
        ${window.renderAvatar(m.avatar, "sm")}
        <div class="chat-bubble">
          <div class="chat-meta">
            <span><strong>${esc(m.nickname)}</strong> ${m.msg_type === "danmaku" ? '<span class="danmaku-badge">弹幕</span>' : ""}</span>
            <span>${esc(timeShort)}</span>
          </div>
          <div class="chat-text" style="color:${esc(m.msg_type === "danmaku" ? m.color : "#f1f5f9")}">${esc(m.content)}</div>
        </div>
      `;
    }
    box.appendChild(div);
    if (scroll) box.scrollTop = box.scrollHeight;
  }

  $("danmaku-colors").querySelectorAll(".color-dot").forEach((dot) => {
    dot.onclick = () => {
      $("danmaku-colors").querySelectorAll(".color-dot").forEach((d) => d.classList.remove("active"));
      dot.classList.add("active");
      state.danmakuColor = dot.dataset.color;
    };
  });

  function sendChat() {
    const input = $("chat-input");
    const content = input.value.trim();
    if (!content) return;
    if (!state.user) return $("auth-modal").classList.remove("hidden");
    wsSend({
      type: "chat",
      content,
      is_danmaku: $("chk-send-danmaku").checked,
      color: state.danmakuColor,
    });
    input.value = "";
  }

  $("btn-send-chat").onclick = sendChat;
  $("chat-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") sendChat();
  });

  // Pomodoro Timer Logic
  $("timer-presets").querySelectorAll(".chip").forEach((chip) => {
    chip.onclick = () => {
      if (state.timerRunning) {
        showToast("请先结束当前计时再切换时长");
        return;
      }
      $("timer-presets").querySelectorAll(".chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      state.timerSelectedMin = Number(chip.dataset.min);
      state.timerSelectedMode = chip.dataset.mode;
      $("timer-display").textContent = formatMMSS(state.timerSelectedMin * 60);
      $("btn-timer-start").textContent = state.timerSelectedMode === "break" ? "☕ 开始休息" : "▶ 开始专注";
    };
  });

  $("btn-timer-start").onclick = () => {
    if (!state.user) return $("auth-modal").classList.remove("hidden");
    const totalSec = state.timerSelectedMin * 60;
    state.timerRunning = true;
    state.timerEndTs = Date.now() + totalSec * 1000;
    $("btn-timer-start").classList.add("hidden");
    $("btn-timer-stop").classList.remove("hidden");
    $("timer-display").classList.toggle("focusing", state.timerSelectedMode === "focusing");
    $("timer-status-label").textContent = state.timerSelectedMode === "focusing" ? "🔥 正在沉浸专注..." : "☕ 正在休息放松...";

    wsSend({
      type: "status_update",
      status: state.timerSelectedMode,
      task: $("task-input").value.trim(),
      duration_min: state.timerSelectedMin,
      remaining_sec: totalSec,
    });

    if (state.timerTickHandle) clearInterval(state.timerTickHandle);
    state.timerTickHandle = setInterval(() => {
      const remSec = Math.ceil((state.timerEndTs - Date.now()) / 1000);
      if (remSec <= 0) {
        finishTimer(true);
      } else {
        $("timer-display").textContent = formatMMSS(remSec);
      }
    }, 500);
  };

  $("btn-timer-stop").onclick = () => finishTimer(false);

  function finishTimer(completed) {
    if (state.timerTickHandle) clearInterval(state.timerTickHandle);
    state.timerRunning = false;
    state.timerEndTs = null;
    $("btn-timer-start").classList.remove("hidden");
    $("btn-timer-stop").classList.add("hidden");
    $("timer-display").classList.remove("focusing");
    $("timer-display").textContent = formatMMSS(state.timerSelectedMin * 60);
    $("timer-status-label").textContent = completed ? "🎉 刚刚完成了一轮！" : "已停止计时";

    if (completed && state.timerSelectedMode === "focusing") {
      window.cyberAudio.playChime();
      wsSend({
        type: "complete_focus",
        minutes: state.timerSelectedMin,
        task: $("task-input").value.trim() || "沉浸专注",
      });
    } else {
      wsSend({
        type: "status_update",
        status: "idle",
        task: $("task-input").value.trim(),
        duration_min: 0,
      });
    }
  }

  // Synced Music & Ambient Sound UI
  function unlockAudioNow() {
    window.cyberAudio.unlock();
    $("audio-unlock-banner").classList.add("hidden");
    if (state.music) updateMusicUI(state.music);
    showToast("🎧 已同步开启房间 Lo-Fi 音效！");
  }

  $("btn-unlock-audio").onclick = unlockAudioNow;
  $("music-banner").onclick = () => {
    if (!window.cyberAudio.unlocked) unlockAudioNow();
    else wsSend({ type: "music_control", cmd: "toggle_play" });
  };

  $("btn-music-play").onclick = () => {
    if (!window.cyberAudio.unlocked) unlockAudioNow();
    wsSend({ type: "music_control", cmd: "toggle_play" });
  };

  $("btn-music-next").onclick = () => {
    if (!window.cyberAudio.unlocked) unlockAudioNow();
    wsSend({ type: "music_control", cmd: "next_track" });
  };

  $("btn-play-url").onclick = () => {
    const url = $("custom-audio-url").value.trim();
    const title = $("custom-audio-title").value.trim();
    if (!url.startsWith("http://") && !url.startsWith("https://")) {
      showToast("请输入 http:// 或 https:// 开头的音频直链");
      return;
    }
    if (!window.cyberAudio.unlocked) unlockAudioNow();
    wsSend({ type: "music_control", cmd: "play_url", audio_url: url, title: title || "同学点歌" });
    $("custom-audio-url").value = "";
    $("custom-audio-title").value = "";
  };

  $("vol-music").oninput = (e) => window.cyberAudio.setMusicVolume(e.target.value);
  $("vol-rain").oninput = (e) => {
    window.cyberAudio.setAmbient("rain", e.target.value);
    if (window.cyberAudio.unlocked) $("audio-unlock-banner").classList.add("hidden");
  };
  $("vol-fire").oninput = (e) => {
    window.cyberAudio.setAmbient("fire", e.target.value);
    if (window.cyberAudio.unlocked) $("audio-unlock-banner").classList.add("hidden");
  };
  $("vol-wave").oninput = (e) => {
    window.cyberAudio.setAmbient("wave", e.target.value);
    if (window.cyberAudio.unlocked) $("audio-unlock-banner").classList.add("hidden");
  };

  function renderPresetTracks() {
    const box = $("preset-tracks");
    box.innerHTML = state.presets
      .map((p) => {
        const active = state.music && state.music.mode === "synth" && state.music.track_id === p.id ? "active" : "";
        return `
          <button class="track-btn ${active}" data-track="${esc(p.id)}">
            <div style="font-size:12px;font-weight:600;">${esc(p.title)}</div>
            <small>${esc(p.mood)} · ${p.bpm} BPM</small>
          </button>`;
      })
      .join("");
    box.querySelectorAll("[data-track]").forEach((btn) => {
      btn.onclick = () => {
        if (!window.cyberAudio.unlocked) unlockAudioNow();
        wsSend({ type: "music_control", cmd: "select_preset", track_id: btn.dataset.track });
      };
    });
  }

  function updateMusicUI(music, serverTime) {
    if (!music) return;
    window.cyberAudio.syncState(music, serverTime);
    const playingAndLive = music.is_playing && window.cyberAudio.unlocked;
    $("eq-bars").classList.toggle("paused", !playingAndLive);
    $("music-banner-text").textContent = window.cyberAudio.unlocked
      ? `${music.is_playing ? "同步播放" : "已暂停"}：${music.track_title}`
      : `点此开启声音 · ${music.track_title}`;
    renderPresetTracks();
  }

  // Sidebar Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const tab = btn.dataset.tab;
      $("pane-chat").classList.toggle("hidden", tab !== "chat");
      $("pane-rank").classList.toggle("hidden", tab !== "rank");
      $("pane-me").classList.toggle("hidden", tab !== "me");
      if (tab === "me") loadMyStats();
    };
  });

  // Stage Switcher & Pixel Canvas Integration
  function setStageMode(mode) {
    state.stageMode = mode;
    $("stage-tab-desks").classList.toggle("active", mode === "desks");
    $("stage-tab-pixels").classList.toggle("active", mode === "pixels");
    $("desk-grid").classList.toggle("hidden", mode !== "desks");
    $("pixel-stage").classList.toggle("hidden", mode !== "pixels");
    if (mode === "pixels" && state.pixelBoard) {
      state.pixelBoard.render();
    }
  }

  $("stage-tab-desks").onclick = () => setStageMode("desks");
  $("stage-tab-pixels").onclick = () => setStageMode("pixels");

  function updatePixelCountBadge() {
    if (!state.pixelBoard) return;
    $("pixel-count-badge").textContent = `(${state.pixelBoard.pixels.size})`;
  }

  function initPixelBoardUI() {
    const board = new window.PixelBoard($("pixel-canvas"), (x, y, color) => {
      if (!state.user) return $("auth-modal").classList.remove("hidden");
      wsSend({ type: "pixel_place", x, y, color });
    });
    state.pixelBoard = board;

    const setTool = (tool) => {
      board.tool = tool;
      $("tool-brush").classList.toggle("active", tool === "brush");
      $("tool-erase").classList.toggle("active", tool === "erase");
    };

    $("tool-brush").onclick = () => setTool("brush");
    $("tool-erase").onclick = () => setTool("erase");
    $("btn-zoom-in").onclick = () => board.setZoom(3);
    $("btn-zoom-out").onclick = () => board.setZoom(-3);
    $("btn-toggle-grid").onclick = () => {
      const on = board.toggleGrid();
      $("btn-toggle-grid").classList.toggle("active", on);
    };
    $("btn-export-png").onclick = () => {
      const title = ($("room-title").textContent || "nightdesk").replace(/[^\w\u4e00-\u9fa5-]+/g, "");
      board.exportPNG(title || "nightdesk");
      showToast("📸 高清像素画作已开始下载！");
    };

    board.onBlockedErase = (existing) => {
      showToast(`🚫 这格是「${existing.nickname}」画的，只能擦除你自己画的像素哦！`);
    };

    board.onHoverChange = (cell, meta) => {
      const el = $("pixel-inspector");
      if (!cell) {
        el.textContent = "悬停像素查看坐标与画师";
        return;
      }
      if (meta && meta.nickname) {
        const isMine = state.user && meta.user_id === state.user.id;
        const t = (meta.updated_at || "").slice(5, 16);
        el.textContent = `(${cell.x}, ${cell.y}) · ${meta.nickname}${isMine ? " (你的)" : ""} · ${t}`;
      } else {
        el.textContent = `(${cell.x}, ${cell.y}) · 空白像素`;
      }
    };
  }

  // Leaderboard
  function setLbMode(mode) {
    state.lbMode = mode;
    $("btn-lb-today").classList.toggle("active", mode === "today");
    $("btn-lb-all").classList.toggle("active", mode === "all_time");
    $("btn-lb-artists").classList.toggle("active", mode === "artists");
    renderLeaderboard();
  }
  $("btn-lb-today").onclick = () => setLbMode("today");
  $("btn-lb-all").onclick = () => setLbMode("all_time");
  $("btn-lb-artists").onclick = async () => {
    setLbMode("artists");
    try {
      state.leaderboard = await api("/api/leaderboard");
      renderLeaderboard();
    } catch (_) {}
  };

  function renderLeaderboard() {
    const list = state.leaderboard[state.lbMode] || [];
    const box = $("lb-list");
    if (!list.length) {
      const emptyMsg = state.lbMode === "artists"
        ? "还没有像素大触上榜，快去像素共创墙画下第一笔！🎨"
        : "还没有人完成番茄打卡呢，快抢占今日榜首！🔥";
      box.innerHTML = `<div style="text-align:center;color:var(--text-muted);padding:32px 12px;font-size:13px;">${emptyMsg}</div>`;
      return;
    }
    const medals = ["🥇", "🥈", "🥉"];
    box.innerHTML = list
      .map((item, idx) => {
        const metric = state.lbMode === "artists" ? `${item.pixels} 像素` : `${item.minutes} 分钟`;
        return `
        <div class="lb-row">
          <div class="lb-rank">${medals[idx] || idx + 1}</div>
          ${window.renderAvatar(item.avatar, "sm")}
          <div class="lb-info">
            <div style="font-size:13px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${esc(item.nickname)}</div>
            <div style="font-size:11px;color:var(--text-muted);">Lv.${item.level_info.level} ${esc(item.level_info.title)} · ☕ ${item.coffees}</div>
          </div>
          <div class="lb-min">${metric}</div>
        </div>
      `;
      })
      .join("");
  }

  // Personal Footprint Pane
  async function loadMyStats() {
    const box = $("me-pane-content");
    if (!state.token) {
      box.innerHTML = `<div style="text-align:center;color:var(--text-muted);padding:24px;">登录后查看你的专属专注足迹</div>`;
      return;
    }
    try {
      const data = await api("/api/me");
      state.user = data.user;
      updateUserChip();
      const u = data.user;
      const lv = u.level_info;
      const pct = lv.next_min > lv.floor_min
        ? Math.min(100, Math.round(((lv.current_min - lv.floor_min) / (lv.next_min - lv.floor_min)) * 100))
        : 100;

      const logsHtml = (data.recent_logs || []).length
        ? data.recent_logs
            .map((l) => `
              <div class="lb-row" style="justify-content:space-between;">
                <div style="min-width:0;">
                  <div style="font-size:13px;font-weight:600;">🍅 ${esc(l.task)}</div>
                  <div style="font-size:11px;color:var(--text-muted);">${esc(l.room_name || "")} · ${esc(l.completed_at)}</div>
                </div>
                <div class="lb-min">+${l.minutes}m</div>
              </div>`)
            .join("")
        : `<div style="font-size:12px;color:var(--text-muted);text-align:center;padding:16px;">完成你的第一次番茄钟打卡，这里就会记录你的每一步努力！</div>`;

      box.innerHTML = `
        <div class="lb-row" style="padding:12px;">
          ${window.renderAvatar(u.avatar, "lg")}
          <div style="flex:1;min-width:0;">
            <div style="font-size:16px;font-weight:700;">${esc(u.nickname)}</div>
            <div style="font-size:12px;color:var(--accent-amber);margin-top:2px;">Lv.${lv.level} · ${esc(lv.title)}</div>
            <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>
            <div style="font-size:10px;color:var(--text-muted);margin-top:4px;">下一等级：${esc(lv.next_title)} (${lv.current_min}/${lv.next_min}分钟)</div>
          </div>
        </div>
        <div class="stat-grid">
          <div class="stat-box"><div class="stat-val">${u.today_focus_minutes}m</div><div class="stat-lbl">今日专注</div></div>
          <div class="stat-box"><div class="stat-val">${u.total_focus_minutes}m</div><div class="stat-lbl">累计专注</div></div>
          <div class="stat-box"><div class="stat-val">⚡ ${u.paint_charges ?? 0}</div><div class="stat-lbl">无冷却颜料</div></div>
          <div class="stat-box"><div class="stat-val">🎨 ${u.pixels_placed ?? 0}</div><div class="stat-lbl">共创像素格</div></div>
          <div class="stat-box"><div class="stat-val">👍 ${u.likes_received}</div><div class="stat-lbl">收获加油</div></div>
          <div class="stat-box"><div class="stat-val">☕ ${u.coffees_received}</div><div class="stat-lbl">收到咖啡</div></div>
        </div>
        <div style="font-size:13px;font-weight:700;margin-top:6px;">📝 最近打卡记录</div>
        ${logsHtml}
      `;
    } catch (_) {}
  }

  // Boot
  async function boot() {
    initPixelBoardUI();
    renderAvatarPicker("register-avatar-picker", state.regAvatar, (k) => (state.regAvatar = k));
    await loadRooms();
    if (state.token) {
      try {
        const data = await api("/api/me");
        state.user = data.user;
        updateUserChip();
        $("auth-modal").classList.add("hidden");
        await attemptEnterRoom(state.currentRoomId);
        loadMyStats();
        return;
      } catch (_) {
        localStorage.removeItem(TOKEN_KEY);
        state.token = "";
      }
    }
    $("auth-modal").classList.remove("hidden");
  }

  boot();
})();
