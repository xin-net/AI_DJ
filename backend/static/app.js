const state = {
  mode: "IDLE",
  sessionId: null,
  runId: null,
  queue: [],
  idx: -1,
  currentQueueKey: "",
  playedQueueKeys: new Set(),
  flowId: 0,
  submitting: false,
  stream: null,
  advancing: false,
  songTimer: null,
  ambientTimer: null,
  memoryNote: "",
  history: [],
  playbackBuffer: [],
  finalPlanReady: false,
  startedPlayback: false,
  waitingForBuffer: false,
  statusMessageEl: null,
  playlistReadyToShow: false,
  playlistAnchorEl: null,
  selectedSessionId: null,
  streamReconnectAttempts: 0,
  planPollTimer: null,
  planPollAttempts: 0,
  appliedSessionEventKeys: new Set(),
  currentAudio: null,
  currentAudioItem: null,
  currentAudioKind: "",
  currentAudioResolve: null,
  currentAudioSettled: false,
  playbackWatchdog: null,
  lastAudioTime: 0,
  lastProgressAt: 0,
  playbackStartedAt: 0,
  userPausedAudio: false,
  programmaticAudioPause: false,
  wakeLock: null,
  activeTurns: [],
  activePendingViewId: "",
};

const refs = {
  stateBadge: document.getElementById("stateBadge"),
  stateHint: document.getElementById("stateHint"),
  stateMascot: document.getElementById("stateMascot"),
  userInput: document.getElementById("userInput"),
  sendBtn: document.getElementById("sendBtn"),
  newChatBtn: document.getElementById("newChatBtn"),
  nextBtn: document.getElementById("nextBtn"),
  instantReply: document.getElementById("instantReply"),
  chatMessages: document.getElementById("chatMessages"),
  liveContent: document.getElementById("liveContent"),
  memoryPrompt: document.getElementById("memoryPrompt"),
  rememberBtn: document.getElementById("rememberBtn"),
  skipMemoryBtn: document.getElementById("skipMemoryBtn"),
  playlistCard: document.getElementById("playlistCard"),
  playlistList: document.getElementById("playlistList"),
  bufferStatus: document.getElementById("bufferStatus"),
  meToggleBtn: document.getElementById("meToggleBtn"),
  meCloseBtn: document.getElementById("meCloseBtn"),
  meDrawer: document.getElementById("meDrawer"),
  styleKeywords: document.getElementById("styleKeywords"),
  styleProfile: document.getElementById("styleProfile"),
  historyList: document.getElementById("historyList"),
  sidebarToggleBtn: document.getElementById("sidebarToggleBtn"),
  sidebarBackdrop: document.getElementById("sidebarBackdrop"),
  historySidebar: document.querySelector(".history-sidebar"),
  globalAudio: document.getElementById("globalAudio"),
};
refs.instantReply.style.display = "none";

function showToast(text) {
  if (!text) return;
  const toast = document.createElement("div");
  toast.className = "app-toast";
  toast.textContent = text;
  document.body.appendChild(toast);
  requestAnimationFrame(() => toast.classList.add("is-visible"));
  setTimeout(() => {
    toast.classList.remove("is-visible");
    setTimeout(() => toast.remove(), 220);
  }, 2200);
}

function confirmInterruptBeforeSend() {
  return new Promise((resolve) => {
    const overlay = document.createElement("div");
    overlay.className = "confirm-overlay";
    overlay.innerHTML = `
      <section class="confirm-card" role="dialog" aria-modal="true" aria-label="确认中断当前电台">
        <p>当前电台会停止，确定按这条新消息重新安排吗？</p>
        <div class="confirm-actions">
          <button type="button" class="confirm-ok">好的</button>
          <button type="button" class="confirm-cancel ghost">不用了</button>
        </div>
      </section>
    `;
    document.body.appendChild(overlay);
    const cleanup = (value) => {
      overlay.classList.remove("is-visible");
      setTimeout(() => overlay.remove(), 160);
      resolve(value);
    };
    overlay.querySelector(".confirm-ok")?.addEventListener("click", () => cleanup(true));
    overlay.querySelector(".confirm-cancel")?.addEventListener("click", () => cleanup(false));
    overlay.addEventListener("click", (event) => {
      if (event.target === overlay) cleanup(false);
    });
    requestAnimationFrame(() => overlay.classList.add("is-visible"));
  });
}

const stateText = {
  IDLE: "现在想听什么？",
  ARRANGING: "正在为你安排",
  LIVE: "正在打歌",
  FINISHED: "这一段结束了，要继续吗？",
};

const stateSkin = {
  IDLE: "idle",
  ARRANGING: "arranging",
  LIVE: "live",
  FINISHED: "finished",
};

const PLAYBACK_STORAGE_KEY = "ai_dj_playback_state_v1";


function initializeChatTemplates() {
  refs.liveContent.hidden = true;
  refs.playlistCard.hidden = true;
  refs.memoryPrompt.hidden = true;
  refs.rememberBtn.disabled = false;
  refs.skipMemoryBtn.disabled = false;
  state.playlistReadyToShow = false;
  renderBufferStatus([]);
}

function setState(mode) {
  state.mode = mode;
  refs.stateBadge.textContent = mode;
  refs.stateBadge.innerHTML = `<i aria-hidden="true"></i>${escapeHtml(mode)}`;
  refs.stateBadge.className = `state-badge state-${stateSkin[mode] || "idle"}`;
  if (refs.stateMascot) {
    refs.stateMascot.className = `state-mascot ${stateSkin[mode] || "idle"}`;
  }
  refs.stateHint.textContent = stateText[mode] || "";
  if (refs.nextBtn) refs.nextBtn.disabled = mode !== "LIVE";
  refs.sendBtn.disabled = state.submitting;
  if (refs.newChatBtn) refs.newChatBtn.disabled = false;
  if (mode === "LIVE") {
    requestPlaybackWakeLock();
  } else {
    releasePlaybackWakeLock();
  }
}

function appendChatMessage(role, text, meta = "") {
  if (!refs.chatMessages || !text) return null;
  const article = document.createElement("article");
  article.className = `chat-message ${role}`;
  const label = role === "user" ? "你" : "DJ";
  article.innerHTML = `
    <span class="bubble-label">${escapeHtml(label)}${meta ? ` · ${escapeHtml(meta)}` : ""}</span>
    <div class="bubble">${escapeHtml(text).replace(/\n/g, "<br>")}</div>
  `;
  refs.chatMessages.appendChild(article);
  refs.chatMessages.scrollTop = refs.chatMessages.scrollHeight;
  return article;
}

function appendSongMessage(item, progress) {
  if (!refs.chatMessages || item._chatRendered) return;
  item._chatRendered = true;
  const article = document.createElement("article");
  article.className = "chat-message assistant song-bubble";
  article.innerHTML = `
    <span class="bubble-label">DJ</span>
    <div class="bubble song-now-bubble">
      <div class="song-orbit" aria-hidden="true"><span></span></div>
      <div class="song-now-main">
        <span class="song-chip">正在播放</span>
        <strong>${escapeHtml(item.title || "")}</strong>
        <small>${escapeHtml(item.artist || "")}</small>
      </div>
      <div class="song-playback-host"></div>
    </div>
  `;
  item._songArticle = article;
  item._playbackHost = article.querySelector(".song-playback-host");
  refs.chatMessages.appendChild(article);
  refs.chatMessages.scrollTop = refs.chatMessages.scrollHeight;
}

function appendArchivedSongMessage(item) {
  if (!refs.chatMessages || !item) return;
  const article = document.createElement("article");
  article.className = "chat-message assistant song-bubble archived-song";
  article.innerHTML = `
    <span class="bubble-label">DJ</span>
    <div class="bubble song-now-bubble">
      <div class="song-orbit" aria-hidden="true"><span></span></div>
      <div class="song-now-main">
        <span class="song-chip">已安排</span>
        <strong>${escapeHtml(item.title || "")}</strong>
        <small>${escapeHtml(item.artist || "")}</small>
      </div>
    </div>
  `;
  refs.chatMessages.appendChild(article);
  refs.chatMessages.scrollTop = refs.chatMessages.scrollHeight;
}

function appendArchivedPlaylist(queue, label = "本轮歌单", status = "已更新") {
  if (!refs.chatMessages) return null;
  const songs = queue.filter((item) => item.type === "song");
  if (!songs.length) return null;
  const article = document.createElement("article");
  article.className = "chat-message assistant playlist-card archived-playlist-card";
  article.innerHTML = `
    <span class="bubble-label">DJ · ${escapeHtml(label)}</span>
    <div class="bubble playlist-bubble">
      <div class="buffer-status">${escapeHtml(status)}</div>
      <ol>
        ${songs.map((song, index) => `
          <li>
            <span>${index + 1}.</span>
            <strong>${escapeHtml(song.title || "")}</strong>
            <em>- ${escapeHtml(song.artist || "")}</em>
          </li>
        `).join("")}
      </ol>
    </div>
  `;
  refs.chatMessages.appendChild(article);
  return article;
}

function isActiveRunning() {
  return state.mode === "ARRANGING" || state.mode === "LIVE";
}

function isViewingActiveSession() {
  return Boolean(state.sessionId) && state.selectedSessionId === state.sessionId;
}

function queueItemWasExperienced(item) {
  if (!item) return false;
  const key = queueKey(item);
  if (state.playedQueueKeys.has(key)) return true;
  if (item.type === "speech") return Boolean(item._chatRendered);
  if (item.type === "song") {
    if (item._songArticle || item._playbackDone) return true;
    return state.currentAudioItem && queueKey(state.currentAudioItem) === key;
  }
  return false;
}

function freezeCurrentActivePlaylist() {
  if (!isViewingActiveSession() || !state.playlistAnchorEl?.isConnected) return;
  const experiencedQueue = state.queue.filter(queueItemWasExperienced);
  if (!experiencedQueue.some((item) => item.type === "song")) {
    refs.playlistCard.hidden = true;
    return;
  }
  const frozenCard = appendArchivedPlaylist(experiencedQueue, "本轮歌单", "已中断");
  if (frozenCard && refs.playlistCard.isConnected) {
    refs.chatMessages.insertBefore(frozenCard, refs.playlistCard);
  }
  refs.playlistCard.hidden = true;
}

function findActiveTurnByRun(runId = "") {
  if (!runId) return null;
  return state.activeTurns.find((turn) => turn.runId === runId) || null;
}

function activeTurnForCurrentRun() {
  return findActiveTurnByRun(state.runId) || state.activeTurns[state.activeTurns.length - 1] || null;
}

function addActiveTurnEntries(runId, entries) {
  const turn = findActiveTurnByRun(runId);
  if (!turn || !Array.isArray(entries)) return;
  addArchivedEntries(turn, entries);
}

function queueItemIsCurrent(item) {
  if (!item) return false;
  const key = queueKey(item);
  return (
    key === state.currentQueueKey
    || (state.currentAudioItem && queueKey(state.currentAudioItem) === key)
  );
}

function queueItemWasReached(item) {
  return queueItemWasExperienced(item) || queueItemIsCurrent(item);
}

function renderActiveSessionView() {
  if (!state.sessionId) return;
  state.selectedSessionId = state.sessionId;
  resetChatDom();
  let currentAckArticle = null;
  const currentTurn = activeTurnForCurrentRun();
  const turns = state.activeTurns.length ? state.activeTurns : [];
  turns.forEach((turn) => {
    if (turn.user) appendChatMessage("user", turn.user);
    if (turn.ack) {
      const ackArticle = appendChatMessage("assistant", turn.ack, "即时回复");
      if (turn === currentTurn) currentAckArticle = ackArticle;
    } else if (turn === currentTurn) {
      setLiveStatus("正在给你排歌...");
    }
    if (turn !== currentTurn) {
      appendArchivedPlaylist(turn.queue.filter(queueItemWasReached), "本轮歌单", turn.interrupted ? "已中断" : "已更新");
    }
    turn.queue.forEach((item) => {
      if (!queueItemWasReached(item)) return;
      if (item.type === "speech") {
        item._chatRendered = true;
        appendChatMessage("assistant", item.text || "");
      } else if (item.type === "song") {
        if (queueItemIsCurrent(item) && !item._playbackDone) {
          item._chatRendered = false;
          appendSongMessage(item, `${state.idx + 1} / ${state.queue.length}`);
          renderSongItem(item, `${state.idx + 1} / ${state.queue.length}`);
          if (refs.globalAudio?.src) {
            const host = item._playbackHost?.querySelector(".song-audio-host");
            mountGlobalAudio(host, true);
          }
        } else {
          appendArchivedSongMessage(item);
        }
      }
    });
  });
  if (currentAckArticle) {
    state.playlistAnchorEl = currentAckArticle;
  }
  state.statusMessageEl = null;
  state.playlistReadyToShow = state.queue.some((item) => item.type === "song");
  drawPlaylist(state.queue);
  if (state.waitingForBuffer && isViewingActiveSession()) {
    setLiveStatus("下一段还在准备，稍等一下就接上。");
  } else if (!state.startedPlayback && state.mode === "ARRANGING" && currentTurn?.ack) {
    setLiveStatus("正在安排歌曲...");
  }
  refs.chatMessages.scrollTop = refs.chatMessages.scrollHeight;
}

function settleSongMessage(item) {
  if (!item) return;
  item._playbackDone = true;
  item._songArticle?.classList.add("is-finished");
  const chip = item._songArticle?.querySelector(".song-chip");
  if (chip) chip.textContent = "已安排";
  if (item._playbackHost && refs.liveContent.parentNode === item._playbackHost) {
    refs.liveContent.hidden = true;
    refs.liveContent.innerHTML = "";
    refs.liveContent.style.display = "none";
  }
  drawPlaylist(state.queue);
}

function ensureStatusMessage() {
  const article = state.statusMessageEl?.isConnected
    ? state.statusMessageEl
    : document.createElement("article");
  if (!article.isConnected) {
    article.className = "chat-message assistant status-message";
    article.innerHTML = `
      <span class="bubble-label">DJ</span>
      <div class="bubble status-bubble"></div>
    `;
  }
  refs.chatMessages.appendChild(article);
  state.statusMessageEl = article;
  return article;
}

function clearStatusMessage() {
  if (state.statusMessageEl?.isConnected) {
    state.statusMessageEl.remove();
  }
  state.statusMessageEl = null;
}

function setLiveStatus(text, busy = true) {
  if (!text) return;
  const article = ensureStatusMessage();
  const bubble = article.querySelector(".status-bubble");
  bubble.innerHTML = `
    ${busy ? '<span class="typing-dots" aria-hidden="true"><i></i><i></i><i></i></span>' : ""}
    <span>${escapeHtml(text)}</span>
  `;
  refs.chatMessages.scrollTop = refs.chatMessages.scrollHeight;
}

async function requestPlaybackWakeLock() {
  if (!("wakeLock" in navigator) || state.wakeLock) return;
  try {
    state.wakeLock = await navigator.wakeLock.request("screen");
    state.wakeLock.addEventListener("release", () => {
      state.wakeLock = null;
    });
  } catch (err) {
    state.wakeLock = null;
  }
}

function releasePlaybackWakeLock() {
  if (!state.wakeLock) return;
  const lock = state.wakeLock;
  state.wakeLock = null;
  lock.release().catch(() => {});
}

function clearPlaybackWatchdog() {
  if (state.playbackWatchdog) {
    clearInterval(state.playbackWatchdog);
    state.playbackWatchdog = null;
  }
}

function pauseAudioProgrammatically(audio) {
  if (!audio) return;
  state.programmaticAudioPause = true;
  audio.pause();
  setTimeout(() => {
    state.programmaticAudioPause = false;
  }, 250);
}

function showPlaybackResumePrompt() {
  const article = ensureStatusMessage();
  const bubble = article.querySelector(".status-bubble");
  bubble.innerHTML = `
    <span>${escapeHtml("手机刚刚暂停了播放，点一下继续接上。")}</span>
    <button class="inline-resume-btn" type="button">继续播放</button>
  `;
  const button = bubble.querySelector(".inline-resume-btn");
  button?.addEventListener("click", () => resumeInterruptedPlayback({ force: true }), { once: true });
  refs.chatMessages.scrollTop = refs.chatMessages.scrollHeight;
}

async function unlockGlobalAudio() {
  const audio = refs.globalAudio;
  if (!audio || audio.dataset.unlocked === "true") return;
  try {
    audio.muted = true;
    audio.src = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAESsAACJWAAACABAAZGF0YQAAAAA=";
    await audio.play();
    pauseAudioProgrammatically(audio);
    audio.removeAttribute("src");
    audio.load();
    audio.muted = false;
    audio.dataset.unlocked = "true";
  } catch (err) {
    audio.muted = false;
  }
}

async function resumeInterruptedPlayback(options = {}) {
  if (state.userPausedAudio && !options.force) return;
  const audio = state.currentAudio;
  if (!audio || audio.ended) {
    clearStatusMessage();
    if (state.mode === "LIVE" && !state.advancing) await showNext();
    return;
  }
  try {
    state.userPausedAudio = false;
    await audio.play();
    state.lastProgressAt = Date.now();
    clearStatusMessage();
    requestPlaybackWakeLock();
  } catch (err) {
    showPlaybackResumePrompt();
  }
}

async function recoverPlaybackAfterVisibilityChange() {
  if (document.hidden) return;
  if (state.mode === "LIVE") requestPlaybackWakeLock();
  const audio = state.currentAudio;
  if (!audio) return;
  if (audio.ended || (Number.isFinite(audio.duration) && audio.duration > 0 && audio.currentTime >= audio.duration - 0.4)) {
    audio.dispatchEvent(new Event("ended"));
    return;
  }
  if (audio.paused) {
    await resumeInterruptedPlayback();
  }
}

function closeStream() {
  if (state.stream) {
    state.stream.close();
    state.stream = null;
  }
}

function clearPlanPoll() {
  if (state.planPollTimer) {
    clearTimeout(state.planPollTimer);
    state.planPollTimer = null;
  }
  state.planPollAttempts = 0;
}

function buildPlanReadyFromSessionDetail(detail) {
  const plan = detail?.plan || {};
  const liveQueue = Array.isArray(plan.live_queue) ? plan.live_queue : [];
  if (!liveQueue.length) return null;
  let instantReply = "";
  const messages = Array.isArray(detail.messages) ? detail.messages : [];
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    if (messages[i]?.role === "assistant_ack") {
      instantReply = messages[i].content || "";
      break;
    }
  }
  return {
    session_id: detail.session_id,
    run_id: plan.run_id || "",
    instant_reply: instantReply,
    mood_reading: plan.mood_reading || "",
    surface_emotion: plan.surface_emotion || "",
    deep_need: plan.deep_need || "",
    mood_arc: plan.mood_arc || "",
    closing_script: plan.closing_script || "",
    memory_note: plan.memory_note || "",
    live_queue: liveQueue,
    playback_buffer: Array.isArray(plan.playback_buffer) ? plan.playback_buffer : [],
    state: "LIVE",
  };
}

function latestPlanFailedEvent(detail) {
  const events = Array.isArray(detail?.events) ? detail.events : [];
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const event = events[i];
    const payload = event?.payload || {};
    if (event?.event_type === "plan_failed" && (!state.runId || payload.run_id === state.runId)) {
      return payload;
    }
  }
  return null;
}

function sessionEventKey(event) {
  const payload = event?.payload || {};
  return [
    event?.event_type || "",
    payload.run_id || "",
    payload.phase || "",
    payload.position ?? "",
    Array.isArray(payload.ready_positions) ? payload.ready_positions.join(",") : "",
  ].join("|");
}

function eventMatchesCurrentRun(event) {
  const payload = event?.payload || {};
  return !state.runId || !payload.run_id || payload.run_id === state.runId;
}

function payloadMatchesCurrentRun(payload = {}) {
  return !state.runId || !payload.run_id || payload.run_id === state.runId;
}

async function applyReplayableSessionEvents(detail) {
  const events = Array.isArray(detail?.events) ? detail.events : [];
  let changed = false;
  for (const event of events) {
    if (!eventMatchesCurrentRun(event)) continue;
    const key = sessionEventKey(event);
    if (state.appliedSessionEventKeys.has(key)) continue;
    const payload = event.payload || {};
    if (event.event_type === "slot_ready") {
      state.appliedSessionEventKeys.add(key);
      upsertBufferSlot(payload.buffer_slot);
      addQueueEntries(payload.queue_entries || []);
      addActiveTurnEntries(payload.run_id || "", payload.queue_entries || []);
      state.playlistReadyToShow = state.queue.some((item) => item.type === "song");
      drawPlaylist(state.queue);
      renderBufferStatus(state.playbackBuffer, currentQueuePosition());
      changed = true;
    } else if (event.event_type === "closing_ready") {
      state.appliedSessionEventKeys.add(key);
      addQueueEntries(payload.queue_entries || []);
      addActiveTurnEntries(payload.run_id || "", payload.queue_entries || []);
      changed = true;
    } else if (event.event_type === "plan_skeleton_ready" && !state.startedPlayback) {
      state.appliedSessionEventKeys.add(key);
      setLiveStatus(`歌单方向已确定，正在并行验证 ${payload.positions?.length || 0} 段缓冲...`);
    } else if (event.event_type === "validation_started" && !state.startedPlayback) {
      state.appliedSessionEventKeys.add(key);
      setLiveStatus(`${payload.phase === "reselected" ? "正在重选失败槽位" : "正在并行验证歌曲"}...`);
    } else if (event.event_type === "slot_validated" && !state.startedPlayback) {
      state.appliedSessionEventKeys.add(key);
      const status = payload.status === "ready" ? "已验证" : "需要重选";
      setLiveStatus(`第 ${payload.position} 段${status}，缓冲区继续准备中...`);
    } else if (event.event_type === "reselect_started" && !state.startedPlayback) {
      state.appliedSessionEventKeys.add(key);
      setLiveStatus("有候选歌曲不可用，正在后台重新选歌...");
    }
  }
  if (changed) {
    await maybeStartOrResumePlayback();
  }
  return changed;
}

async function applyPlanReadyData(data) {
  if (!data || state.finalPlanReady) return;
  state.finalPlanReady = true;
  addQueueEntries(data.live_queue || []);
  addActiveTurnEntries(data.run_id || "", data.live_queue || []);
  state.playbackBuffer = data.playback_buffer || [];
  state.memoryNote = data.memory_note || "";
  clearStatusMessage();
  state.playlistReadyToShow = true;
  drawPlaylist(state.queue);
  renderBufferStatus(state.playbackBuffer);
  closeStream();
  clearPlanPoll();
  await maybeStartOrResumePlayback();
}

function applyPlanFailedData(data) {
  const message = data?.message || "模型生成失败";
  setLiveStatus(`生成失败：${message}`, false);
  appendChatMessage("assistant", `这次生成失败了：${message}`, data?.stage || "error");
  setState("IDLE");
  closeStream();
  clearPlanPoll();
}

async function inspectSessionForCompletion() {
  if (!state.sessionId || state.finalPlanReady) return false;
  const resp = await fetch(`/api/dj/session/${encodeURIComponent(state.sessionId)}`, { cache: "no-store" });
  if (!resp.ok) return false;
  const detail = await resp.json();
  const failed = latestPlanFailedEvent(detail);
  if (failed) {
    applyPlanFailedData(failed);
    return true;
  }
  await applyReplayableSessionEvents(detail);
  const ready = buildPlanReadyFromSessionDetail(detail);
  if (ready && (!state.runId || !ready.run_id || ready.run_id === state.runId)) {
    await applyPlanReadyData(ready);
    return true;
  }
  return false;
}

function startPlanPolling() {
  if (!state.sessionId || state.finalPlanReady || state.planPollTimer) return;
  const tick = async () => {
    state.planPollTimer = null;
    if (!["ARRANGING", "LIVE"].includes(state.mode) || state.finalPlanReady) return;
    state.planPollAttempts += 1;
    try {
      const done = await inspectSessionForCompletion();
      if (done) return;
    } catch (err) {
      // Mobile browsers can transiently lose the connection; keep polling.
    }
    if (state.planPollAttempts === 40) {
      setLiveStatus("连接不稳定，我会继续从服务器同步进度...", true);
    }
    state.planPollTimer = setTimeout(tick, 3000);
  };
  state.planPollTimer = setTimeout(tick, 2500);
}

async function recoverStreamConnection() {
  if (state.mode !== "ARRANGING" || !state.sessionId || state.finalPlanReady) return;
  setLiveStatus("连接有点不稳，我在继续等服务器结果...");
  startPlanPolling();
  try {
    const done = await inspectSessionForCompletion();
    if (done) return;
  } catch (err) {
    // Reconnect below.
  }
  if (state.streamReconnectAttempts < 3) {
    state.streamReconnectAttempts += 1;
    setTimeout(() => {
      if (state.mode === "ARRANGING" && !state.finalPlanReady) {
        openPlanStream(state.sessionId, state.runId);
      }
    }, 1200 * state.streamReconnectAttempts);
  }
}

function clearSongTimer() {
  if (state.songTimer) {
    clearTimeout(state.songTimer);
    state.songTimer = null;
  }
  if (state.ambientTimer) {
    clearTimeout(state.ambientTimer);
    state.ambientTimer = null;
  }
}

function openPlanStream(sessionId, runId) {
  closeStream();
  if (typeof EventSource === "undefined") {
    setLiveStatus("当前浏览器不支持实时连接，正在用轮询等待结果...");
    startPlanPolling();
    return;
  }
  const q = runId ? `?run_id=${encodeURIComponent(runId)}` : "";
  const es = new EventSource(`/api/dj/session/${sessionId}/stream${q}`);
  state.stream = es;
  startPlanPolling();

  es.addEventListener("plan_started", () => {
    if (!isViewingActiveSession()) return;
    renderArranging(refs.liveContent.dataset.ackText || "");
  });

  es.addEventListener("plan_skeleton_ready", (evt) => {
    if (!isViewingActiveSession()) return;
    if (state.startedPlayback) return;
    const data = JSON.parse(evt.data);
    if (!payloadMatchesCurrentRun(data)) return;
    setLiveStatus(`歌单方向已确定，正在并行验证 ${data.positions?.length || 0} 段缓冲...`);
  });

  es.addEventListener("validation_started", (evt) => {
    if (!isViewingActiveSession()) return;
    if (state.startedPlayback) return;
    const data = JSON.parse(evt.data);
    if (!payloadMatchesCurrentRun(data)) return;
    setLiveStatus(`${data.phase === "reselected" ? "正在重选失败槽位" : "正在并行验证歌曲"}...`);
  });

  es.addEventListener("slot_validated", (evt) => {
    if (!isViewingActiveSession()) return;
    if (state.startedPlayback) return;
    const data = JSON.parse(evt.data);
    if (!payloadMatchesCurrentRun(data)) return;
    const status = data.status === "ready" ? "已验证" : "需要重选";
    setLiveStatus(`第 ${data.position} 段${status}，缓冲区继续准备中...`);
  });

  es.addEventListener("reselect_started", () => {
    if (!isViewingActiveSession()) return;
    if (state.startedPlayback) return;
    setLiveStatus("有候选歌曲不可用，正在后台重新选歌...");
  });

  es.addEventListener("slot_ready", async (evt) => {
    const data = JSON.parse(evt.data);
    if (!payloadMatchesCurrentRun(data)) return;
    state.appliedSessionEventKeys.add(["slot_ready", data.run_id || "", data.phase || "", data.position ?? "", Array.isArray(data.ready_positions) ? data.ready_positions.join(",") : ""].join("|"));
    upsertBufferSlot(data.buffer_slot);
    addQueueEntries(data.queue_entries || []);
    addActiveTurnEntries(data.run_id || "", data.queue_entries || []);
    state.playlistReadyToShow = state.queue.some((item) => item.type === "song");
    drawPlaylist(state.queue);
    renderBufferStatus(state.playbackBuffer, currentQueuePosition());
    await maybeStartOrResumePlayback();
  });

  es.addEventListener("closing_ready", async (evt) => {
    const data = JSON.parse(evt.data);
    if (!payloadMatchesCurrentRun(data)) return;
    state.appliedSessionEventKeys.add(["closing_ready", data.run_id || "", "", "", ""].join("|"));
    addQueueEntries(data.queue_entries || []);
    addActiveTurnEntries(data.run_id || "", data.queue_entries || []);
    await maybeStartOrResumePlayback();
  });

  es.addEventListener("plan_ready", async (evt) => {
    const data = JSON.parse(evt.data);
    if (!payloadMatchesCurrentRun(data)) return;
    await applyPlanReadyData(data);
  });

  es.addEventListener("plan_failed", (evt) => {
    const data = JSON.parse(evt.data);
    if (!payloadMatchesCurrentRun(data)) return;
    applyPlanFailedData(data);
  });

  es.addEventListener("run_interrupted", (evt) => {
    const data = JSON.parse(evt.data);
    if (!payloadMatchesCurrentRun(data)) return;
    closeStream();
  });

  es.onerror = async () => {
    closeStream();
    await recoverStreamConnection();
  };
}

function renderArranging(text) {
  refs.liveContent.dataset.ackText = text;
  setLiveStatus("正在安排歌曲...");
}

function resetCurrentRunState() {
  clearSongTimer();
  closeStream();
  clearPlanPoll();
  stopGlobalAudio(true, "interrupted_by_user");
  clearStatusMessage();
  state.queue = [];
  state.idx = -1;
  state.currentQueueKey = "";
  state.playedQueueKeys = new Set();
  state.advancing = false;
  state.memoryNote = "";
  state.playbackBuffer = [];
  state.finalPlanReady = false;
  state.startedPlayback = false;
  state.waitingForBuffer = false;
  state.playlistReadyToShow = false;
  state.playlistAnchorEl = null;
  state.streamReconnectAttempts = 0;
  state.planPollAttempts = 0;
  state.appliedSessionEventKeys = new Set();
  refs.memoryPrompt.hidden = true;
  refs.rememberBtn.disabled = false;
  refs.skipMemoryBtn.disabled = false;
  refs.liveContent.hidden = true;
  refs.liveContent.innerHTML = "";
  refs.liveContent.style.display = "none";
  drawPlaylist([]);
  renderBufferStatus([]);
}

async function interruptCurrentRun(reason = "user_interrupt") {
  const sessionId = state.sessionId;
  const runId = state.runId;
  if (reason === "superseded_by_new_message") {
    freezeCurrentActivePlaylist();
  }
  const turn = findActiveTurnByRun(runId);
  if (turn) turn.interrupted = true;
  state.flowId += 1;
  resetCurrentRunState();
  if (sessionId && runId) {
    await fetch(`/api/dj/session/${encodeURIComponent(sessionId)}/interrupt`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ run_id: runId, reason }),
      keepalive: true,
    }).catch(() => {});
  }
}


async function startRadio() {
  const message = refs.userInput.value.trim();
  if (!message || state.submitting) return;
  const targetSessionId = state.selectedSessionId || (isViewingActiveSession() ? state.sessionId : null);
  const shouldInterrupt = isActiveRunning();
  if (shouldInterrupt) {
    const confirmed = await confirmInterruptBeforeSend();
    if (!confirmed) {
      refs.userInput.focus();
      return;
    }
    await interruptCurrentRun("superseded_by_new_message");
  }
  const flowId = state.flowId + 1;
  state.flowId = flowId;
  const pendingViewId = `pending:${flowId}`;
  const startedVisible = !state.selectedSessionId || state.selectedSessionId === targetSessionId || isViewingActiveSession();
  if (!targetSessionId) {
    state.activeTurns = [];
  }
  const activeTurn = {
    user: message,
    ack: "",
    intent: "",
    runId: "",
    queue: [],
    interrupted: false,
    pendingViewId,
  };
  state.activeTurns.push(activeTurn);
  if (startedVisible) {
    state.selectedSessionId = targetSessionId || pendingViewId;
  }
  state.submitting = true;
  unlockGlobalAudio();
  setState("ARRANGING");
  if (startedVisible) appendChatMessage("user", message);
  refs.userInput.value = "";
  refs.instantReply.textContent = "";
  refs.instantReply.style.display = "none";
  state.statusMessageEl = null;
  refs.liveContent.hidden = true;
  refs.liveContent.innerHTML = "";
  if (startedVisible) setLiveStatus("正在听你说...");
  state.queue = [];
  state.idx = -1;
  state.currentQueueKey = "";
  state.playedQueueKeys = new Set();
  state.advancing = false;
  state.memoryNote = "";
  state.playbackBuffer = [];
  state.finalPlanReady = false;
  state.startedPlayback = false;
  state.waitingForBuffer = false;
  state.playlistReadyToShow = false;
  state.playlistAnchorEl = null;
  state.streamReconnectAttempts = 0;
  state.appliedSessionEventKeys = new Set();
  clearPlanPoll();
  refs.memoryPrompt.hidden = true;
  refs.rememberBtn.disabled = false;
  refs.skipMemoryBtn.disabled = false;
  drawPlaylist([]);
  renderBufferStatus([]);

  try {
    const resp = await fetch("/api/dj/message", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message,
        session_id: targetSessionId,
      }),
    });
    if (!resp.ok) {
      let messageText = `HTTP ${resp.status}`;
      try {
        const errorData = await resp.json();
        const detail = errorData.detail || {};
        messageText = detail.message || errorData.message || messageText;
      } catch (parseErr) {
        messageText = `HTTP ${resp.status}`;
      }
      throw new Error(messageText);
    }
    const data = await resp.json();
    if (flowId !== state.flowId) return;
    state.sessionId = data.session_id;
    state.runId = data.run_id || null;
    activeTurn.runId = state.runId;
    activeTurn.ack = data.instant_reply || "";
    activeTurn.intent = data.intent || "radio_request";
    loadMePanel().catch(() => {});
    const ackText = data.instant_reply;
    if (!ackText) throw new Error("后端没有返回即时 DJ 回复");
    const shouldArrangeMusic = (data.intent || "radio_request") === "radio_request";
    const shouldRenderAck = state.selectedSessionId === pendingViewId || state.selectedSessionId === data.session_id;
    if (shouldRenderAck) {
      state.selectedSessionId = data.session_id;
      state.playlistAnchorEl = appendChatMessage("assistant", ackText, "即时回复");
      if (shouldArrangeMusic) {
        renderArranging(ackText);
      } else {
        clearStatusMessage();
      }
    }
    state.submitting = false;
    setState(shouldArrangeMusic ? "ARRANGING" : "IDLE");
    if (data.ack_audio_url) {
      await playAudio(data.ack_audio_url);
    } else {
      await speakWithWebSpeech(ackText);
    }
    if (flowId !== state.flowId) return;
    if (!shouldArrangeMusic) {
      setState("IDLE");
      loadMePanel().catch(() => {});
      return;
    }
    openPlanStream(state.sessionId, state.runId);
  } catch (err) {
    if (flowId !== state.flowId) return;
    setLiveStatus(`请求失败：${err.message}`, false);
    appendChatMessage("assistant", `请求失败：${err.message}`, "error");
    setState("IDLE");
  } finally {
    if (flowId === state.flowId) {
      state.submitting = false;
      refs.sendBtn.disabled = false;
    }
  }
}

function drawPlaylist(queue) {
  if (!isViewingActiveSession()) return;
  const songs = queue.filter((x) => x.type === "song");
  refs.playlistList.innerHTML = "";
  if (!songs.length || !state.playlistReadyToShow) {
    refs.playlistCard.hidden = true;
    return;
  }
  refs.bufferStatus.textContent = state.finalPlanReady ? "已更新" : "更新中";
  const currentItem = currentQueueItem();
  const currentSong = currentItem?.type === "song" && !currentItem?._playbackDone
    ? currentItem
    : null;
  songs.forEach((song, index) => {
    const li = document.createElement("li");
    const isCurrent = currentSong && Number(currentSong.position) === Number(song.position);
    li.className = isCurrent ? "is-current" : "";
    li.innerHTML = `
      <span>${index + 1}.</span>
      <strong>${escapeHtml(song.title)}</strong>
      <em>- ${escapeHtml(song.artist)}</em>
      ${isCurrent ? '<b class="playlist-now">正在播放</b>' : ""}
    `;
    refs.playlistList.appendChild(li);
  });
  refs.playlistCard.hidden = false;
  if (state.playlistAnchorEl?.isConnected) {
    const target = state.playlistAnchorEl.nextSibling;
    if (target !== refs.playlistCard) {
      refs.chatMessages.insertBefore(refs.playlistCard, target);
    }
  } else if (!refs.playlistCard.isConnected) {
    refs.chatMessages.appendChild(refs.playlistCard);
  }
  refs.chatMessages.scrollTop = refs.chatMessages.scrollHeight;
}

function addQueueEntries(entries) {
  const currentKey = state.currentQueueKey || currentQueueItemKey();
  const existing = new Set(state.queue.map(queueKey));
  entries.forEach((entry) => {
    const key = queueKey(entry);
    if (!existing.has(key)) {
      state.queue.push(entry);
      existing.add(key);
    }
  });
  state.queue.sort(compareQueueItems);
  reanchorCurrentQueueIndex(currentKey);
}

function queueKey(item) {
  return [
    item.type || "",
    item.position ?? "",
    item.role || "",
    item.title || "",
    item.artist || "",
    item.text || "",
  ].join("|");
}

function compareQueueItems(a, b) {
  const posA = Number(a.position ?? 500);
  const posB = Number(b.position ?? 500);
  if (posA !== posB) return posA - posB;
  return itemOrder(a) - itemOrder(b);
}

function itemOrder(item) {
  if (item.role === "opening") return -10;
  if (item.role === "intro") return 0;
  if (item.type === "song") return 1;
  if (item.role === "outro") return 2;
  if (item.role === "closing") return 10;
  return 5;
}

function upsertBufferSlot(slot) {
  if (!slot) return;
  const index = state.playbackBuffer.findIndex((item) => item.position === slot.position);
  if (index >= 0) {
    state.playbackBuffer[index] = slot;
  } else {
    state.playbackBuffer.push(slot);
  }
  state.playbackBuffer.sort((a, b) => a.position - b.position);
}

function currentQueueItem() {
  if (state.currentQueueKey) {
    return state.queue.find((item) => queueKey(item) === state.currentQueueKey) || null;
  }
  if (state.idx < 0 || state.idx >= state.queue.length) return null;
  return state.queue[state.idx] || null;
}

function currentQueueItemKey() {
  const item = currentQueueItem();
  return item ? queueKey(item) : "";
}

function reanchorCurrentQueueIndex(currentKey = "") {
  if (!currentKey) return;
  const index = state.queue.findIndex((item) => queueKey(item) === currentKey);
  if (index >= 0) {
    state.idx = index;
    state.currentQueueKey = currentKey;
  }
}

function markQueueItemPlayed(item) {
  if (!item) return;
  state.playedQueueKeys.add(queueKey(item));
}

function nextQueueIndex() {
  const start = Math.max(-1, state.idx) + 1;
  for (let i = start; i < state.queue.length; i += 1) {
    if (!state.playedQueueKeys.has(queueKey(state.queue[i]))) return i;
  }
  return -1;
}

function hasFirstSlotReady() {
  return state.playbackBuffer.some((slot) => slot.position === 1 && slot.status === "ready");
}

function currentQueuePosition() {
  return currentQueueItem()?.position || null;
}

function nextQueueItem() {
  const index = nextQueueIndex();
  return index >= 0 ? state.queue[index] : null;
}

function hasQueueGapBefore(item) {
  if (!item) return false;
  const nextPos = Number(item.position ?? 0);
  if (!Number.isFinite(nextPos)) return false;
  if (nextPos >= 999) return !state.finalPlanReady;
  const currentPos = Number(currentQueueItem()?.position ?? 0);
  if (!Number.isFinite(currentPos)) return false;
  return nextPos > Math.max(0, currentPos) + 1;
}

function hasPlayableNextItem() {
  const item = nextQueueItem();
  return Boolean(item) && !hasQueueGapBefore(item);
}

async function maybeStartOrResumePlayback() {
  if (!state.startedPlayback && hasFirstSlotReady()) {
    state.startedPlayback = true;
    clearStatusMessage();
    setState("LIVE");
    await showNext();
    return;
  }
  if (state.waitingForBuffer && hasPlayableNextItem()) {
    state.waitingForBuffer = false;
    await showNext();
    return;
  }
  if (state.waitingForBuffer && state.finalPlanReady) {
    state.waitingForBuffer = false;
    await finishQueue();
  }
}

function renderBufferStatus(buffer, currentPosition = null) {
  // The playlist status now lives in this slot. Keep this function as a compatibility no-op.
}

function reportPlaybackEvent(eventType, item = {}, extra = {}) {
  if (!state.sessionId) return;
  const payload = {
    event_type: eventType,
    run_id: state.runId || "",
    position: Number.isFinite(Number(item.position)) ? Number(item.position) : null,
    queue_index: state.idx,
    title: item.title || "",
    artist: item.artist || "",
    text: item.text || extra.text || "",
    playback_mode: item.playback_mode || "",
    reason: extra.reason || "",
    current_time: Number.isFinite(extra.current_time) ? extra.current_time : null,
    duration: Number.isFinite(extra.duration) ? extra.duration : null,
    alternate_mode: extra.alternate_mode || "",
  };
  fetch(`/api/dj/session/${state.sessionId}/playback-event`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    keepalive: true,
  }).catch(() => {});
}

function audioSnapshot(audio) {
  return {
    current_time: Number.isFinite(audio.currentTime) ? audio.currentTime : null,
    duration: Number.isFinite(audio.duration) ? audio.duration : null,
  };
}

function savePlaybackSnapshot() {
  if (!state.sessionId || !refs.globalAudio || !state.currentAudioItem) return;
  const item = state.currentAudioItem;
  const snapshot = {
    session_id: state.sessionId,
    run_id: state.runId,
    mode: state.mode,
    idx: state.idx,
    kind: state.currentAudioKind,
    item_key: queueKey(item),
    title: item.title || "",
    artist: item.artist || "",
    position: item.position ?? null,
    current_time: Number.isFinite(refs.globalAudio.currentTime) ? refs.globalAudio.currentTime : 0,
    duration: Number.isFinite(refs.globalAudio.duration) ? refs.globalAudio.duration : null,
    updated_at: Date.now(),
  };
  try {
    localStorage.setItem(PLAYBACK_STORAGE_KEY, JSON.stringify(snapshot));
  } catch (err) {
    // Storage can be unavailable in private browsing modes.
  }
}

function readPlaybackSnapshot() {
  try {
    const raw = localStorage.getItem(PLAYBACK_STORAGE_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch (err) {
    return null;
  }
}

function matchingSavedPlaybackTime(item) {
  const snapshot = readPlaybackSnapshot();
  if (!snapshot || !item || !state.sessionId) return 0;
  if (snapshot.session_id !== state.sessionId) return 0;
  if (state.runId && snapshot.run_id && snapshot.run_id !== state.runId) return 0;
  if (snapshot.item_key !== queueKey(item)) return 0;
  if (Date.now() - Number(snapshot.updated_at || 0) > 1000 * 60 * 30) return 0;
  const currentTime = Number(snapshot.current_time || 0);
  return Number.isFinite(currentTime) && currentTime > 0 ? currentTime : 0;
}

function clearPlaybackSnapshot() {
  try {
    localStorage.removeItem(PLAYBACK_STORAGE_KEY);
  } catch (err) {
    // Ignore storage failures.
  }
}

function updateMediaSession(item, kind = "audio") {
  if (!("mediaSession" in navigator) || !item) return;
  const title = item.type === "song" ? item.title || "心频电台" : "DJ 口播";
  const artist = item.type === "song" ? item.artist || "Moodwave AI Radio" : "心频电台";
  try {
    navigator.mediaSession.metadata = new MediaMetadata({
      title,
      artist,
      album: kind === "song" ? "Moodwave AI Radio" : "私人 AI DJ 电台",
    });
    navigator.mediaSession.playbackState = refs.globalAudio?.paused ? "paused" : "playing";
  } catch (err) {
    // Some browsers expose mediaSession partially.
  }
}

function setMediaSessionPlaybackState(value) {
  if (!("mediaSession" in navigator)) return;
  try {
    navigator.mediaSession.playbackState = value;
  } catch (err) {
    // Ignore unsupported states.
  }
}

function setupMediaSessionActions() {
  if (!("mediaSession" in navigator)) return;
  const setHandler = (action, handler) => {
    try {
      navigator.mediaSession.setActionHandler(action, handler);
    } catch (err) {
      // Individual actions vary by browser.
    }
  };
  setHandler("play", () => resumeInterruptedPlayback({ force: true }));
  setHandler("pause", () => {
    state.userPausedAudio = true;
    refs.globalAudio?.pause();
    setMediaSessionPlaybackState("paused");
    savePlaybackSnapshot();
  });
  setHandler("seekto", (details) => {
    if (!refs.globalAudio || !Number.isFinite(details.seekTime)) return;
    refs.globalAudio.currentTime = Math.max(0, details.seekTime);
    savePlaybackSnapshot();
  });
  setHandler("previoustrack", () => {
    if (!refs.globalAudio) return;
    refs.globalAudio.currentTime = 0;
    savePlaybackSnapshot();
  });
  setHandler("nexttrack", () => {
    settleCurrentAudio({ ok: true, reason: "media_session_next", ...audioSnapshot(refs.globalAudio) });
  });
}

function updateMediaSessionPosition() {
  const audio = refs.globalAudio;
  if (!audio || !("mediaSession" in navigator) || typeof navigator.mediaSession.setPositionState !== "function") return;
  const duration = Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : undefined;
  if (!duration) return;
  try {
    navigator.mediaSession.setPositionState({
      duration,
      playbackRate: audio.playbackRate || 1,
      position: Math.min(audio.currentTime || 0, duration),
    });
  } catch (err) {
    // Position state is best-effort across browsers.
  }
}

function setupGlobalAudioEvents() {
  const audio = refs.globalAudio;
  if (!audio || audio.dataset.initialized === "true") return;
  audio.dataset.initialized = "true";
  audio.addEventListener("ended", () => {
    settleCurrentAudio({ ok: true, reason: "ended", ...audioSnapshot(audio) });
  });
  audio.addEventListener("error", () => {
    settleCurrentAudio({ ok: false, reason: `audio_error_${audio.error?.code || "unknown"}`, ...audioSnapshot(audio) });
  });
  audio.addEventListener("timeupdate", () => {
    state.lastAudioTime = Number.isFinite(audio.currentTime) ? audio.currentTime : state.lastAudioTime;
    state.lastProgressAt = Date.now();
    savePlaybackSnapshot();
    updateMediaSessionPosition();
  });
  audio.addEventListener("playing", () => {
    state.userPausedAudio = false;
    state.programmaticAudioPause = false;
    state.lastProgressAt = Date.now();
    clearStatusMessage();
    setMediaSessionPlaybackState("playing");
    updateMediaSession(state.currentAudioItem, state.currentAudioKind);
  });
  audio.addEventListener("pause", () => {
    if (!state.currentAudioSettled) {
      if (!state.programmaticAudioPause && audio.controls) {
        state.userPausedAudio = true;
      }
      setMediaSessionPlaybackState("paused");
      savePlaybackSnapshot();
    }
  });
}

async function playAmbientBridge(durationMs = 4000) {
  return new Promise((resolve) => {
    let settled = false;
    const done = () => {
      if (settled) return;
      settled = true;
      resolve();
    };
    state.ambientTimer = setTimeout(done, durationMs);
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      const ctx = new AudioCtx();
      const bufferSize = Math.max(1, Math.floor(ctx.sampleRate * (durationMs / 1000)));
      const buffer = ctx.createBuffer(1, bufferSize, ctx.sampleRate);
      const data = buffer.getChannelData(0);
      for (let i = 0; i < bufferSize; i += 1) {
        data[i] = (Math.random() * 2 - 1) * 0.035;
      }
      const source = ctx.createBufferSource();
      const gain = ctx.createGain();
      source.buffer = buffer;
      gain.gain.value = 0.22;
      source.connect(gain);
      gain.connect(ctx.destination);
      source.onended = () => {
        ctx.close().catch(() => {});
        done();
      };
      source.start();
    } catch (err) {
      // Timer guard keeps the buffer bridge deterministic when Web Audio is blocked.
    }
  });
}

async function protectBufferGap() {
  state.waitingForBuffer = true;
  reportPlaybackEvent("buffer_wait", {}, { reason: "next_position_not_ready" });
  if (isViewingActiveSession()) {
    if (refs.liveContent.parentNode !== refs.chatMessages) {
      refs.chatMessages.appendChild(refs.liveContent);
    }
    refs.liveContent.hidden = false;
    refs.liveContent.style.display = "";
    refs.liveContent.innerHTML = `
      <div>${escapeHtml("下一段还在进缓冲区，我先留一小段电台空气声。")}</div>
      <div class="arranging-note">${escapeHtml("后台还在准备口播和歌曲，准备好会自动接上。")}</div>
    `;
    refs.chatMessages.scrollTop = refs.chatMessages.scrollHeight;
  }
  reportPlaybackEvent("ambient_bridge", {}, { reason: "buffer_protection" });
  await playAmbientBridge(4000);
  if (hasPlayableNextItem()) {
    state.waitingForBuffer = false;
    await showNext();
    return;
  }
  if (state.finalPlanReady) {
    state.waitingForBuffer = false;
    await finishQueue();
  }
}

async function speakWithWebSpeech(text) {
  if (!window.speechSynthesis) return;
  return new Promise((resolve) => {
    const utter = new SpeechSynthesisUtterance(text);
    utter.lang = "zh-CN";
    utter.rate = 0.95;
    utter.onend = () => resolve();
    utter.onerror = () => resolve();
    window.speechSynthesis.speak(utter);
  });
}

async function playAudio(url, item = null, kind = "speech") {
  return playGlobalAudio(url, item, kind, { visible: false });
}

async function playVisibleAudio(item = null) {
  if (!item?.audio_url) return;
  return playGlobalAudio(item.audio_url, item, "song", { visible: true });
}

function mountGlobalAudio(container = null, visible = false) {
  const audio = refs.globalAudio;
  if (!audio) return null;
  if (visible && container) {
    container.appendChild(audio);
    audio.hidden = false;
    audio.controls = true;
    audio.className = "song-audio global-audio";
  } else {
    document.body.appendChild(audio);
    audio.hidden = true;
    audio.controls = false;
    audio.className = "global-audio";
  }
  return audio;
}

function settleCurrentAudio(result) {
  if (!state.currentAudioResolve || state.currentAudioSettled) return;
  state.currentAudioSettled = true;
  clearPlaybackWatchdog();
  const audio = refs.globalAudio;
  if (audio) {
    pauseAudioProgrammatically(audio);
    audio.removeAttribute("src");
    audio.load();
    audio.hidden = true;
    audio.controls = false;
    document.body.appendChild(audio);
  }
  state.currentAudio = null;
  state.currentAudioItem = null;
  state.currentAudioKind = "";
  setMediaSessionPlaybackState("none");
  clearPlaybackSnapshot();
  const resolve = state.currentAudioResolve;
  state.currentAudioResolve = null;
  resolve(result);
}

function stopGlobalAudio(clearStoredState = true, reason = "stopped") {
  if (state.currentAudioResolve && !state.currentAudioSettled) {
    settleCurrentAudio({ ok: false, reason });
    if (clearStoredState) clearPlaybackSnapshot();
    return;
  }
  clearPlaybackWatchdog();
  const audio = refs.globalAudio;
  if (audio) {
    pauseAudioProgrammatically(audio);
    audio.removeAttribute("src");
    audio.load();
    audio.hidden = true;
    audio.controls = false;
    document.body.appendChild(audio);
  }
  state.currentAudio = null;
  state.currentAudioItem = null;
  state.currentAudioKind = "";
  state.currentAudioSettled = true;
  state.currentAudioResolve = null;
  setMediaSessionPlaybackState("none");
  if (clearStoredState) clearPlaybackSnapshot();
}

function playGlobalAudio(url, item = null, kind = "audio", options = {}) {
  return new Promise((resolve) => {
    const audio = mountGlobalAudio(options.container || refs.liveContent.querySelector(".song-audio-host"), options.visible);
    if (!audio || !url) {
      resolve({ ok: false, reason: "missing_audio_element_or_url" });
      return;
    }
    if (state.currentAudioResolve) {
      settleCurrentAudio({ ok: false, reason: "interrupted_by_new_audio", ...audioSnapshot(audio) });
    }
    state.currentAudioResolve = resolve;
    state.currentAudioSettled = false;
    state.currentAudio = audio;
    state.currentAudioItem = item;
    state.currentAudioKind = kind;
    state.userPausedAudio = false;
    state.programmaticAudioPause = false;
    state.playbackStartedAt = Date.now();
    state.lastAudioTime = Number.isFinite(audio.currentTime) ? audio.currentTime : 0;
    state.lastProgressAt = Date.now();
    const resumeAt = matchingSavedPlaybackTime(item);
    audio.src = url;
    audio.muted = false;
    audio.preload = "auto";
    audio.addEventListener(
      "loadedmetadata",
      () => {
        if (resumeAt > 0 && Number.isFinite(audio.duration) && resumeAt < audio.duration - 1) {
          audio.currentTime = resumeAt;
        }
        updateMediaSessionPosition();
      },
      { once: true },
    );
    updateMediaSession(item, kind);
    savePlaybackSnapshot();
    clearPlaybackWatchdog();
    state.playbackWatchdog = setInterval(() => {
      if (state.currentAudio !== audio || state.currentAudioSettled) return;
      if (audio.ended || (Number.isFinite(audio.duration) && audio.duration > 0 && audio.currentTime >= audio.duration - 0.4)) {
        settleCurrentAudio({ ok: true, reason: "ended_by_watchdog", ...audioSnapshot(audio) });
        return;
      }
      if (document.hidden) return;
      const stalledMs = Date.now() - state.lastProgressAt;
      if (audio.paused) {
        if (state.userPausedAudio) return;
        resumeInterruptedPlayback();
        return;
      }
      if (stalledMs > 20000 && !state.userPausedAudio) {
        audio.play().catch(() => showPlaybackResumePrompt());
      }
    }, 3000);
    audio.play().catch(() => {
      const note = refs.liveContent.querySelector(".arranging-note");
      if (note) {
        note.innerHTML += " · 浏览器阻止了自动播放，请点击播放器开始";
      }
      showPlaybackResumePrompt();
    });
  });
}

async function showNext() {
  if (state.mode !== "LIVE" || state.advancing) return;
  state.advancing = true;
  clearSongTimer();

  const nextItem = nextQueueItem();
  if (hasQueueGapBefore(nextItem)) {
    renderBufferStatus(state.playbackBuffer, currentQueuePosition());
    state.advancing = false;
    await protectBufferGap();
    return;
  }

  const nextIndex = nextQueueIndex();
  if (nextIndex < 0) {
    if (state.finalPlanReady) {
      await finishQueue();
    } else {
      renderBufferStatus(state.playbackBuffer, currentQueuePosition());
      state.advancing = false;
      await protectBufferGap();
      return;
    }
    state.advancing = false;
    return;
  }

  state.idx = nextIndex;
  const item = state.queue[state.idx];
  state.currentQueueKey = queueKey(item);
  renderBufferStatus(state.playbackBuffer, item.position || null);
  drawPlaylist(state.queue);
  const progress = `${state.idx + 1} / ${state.queue.length}`;
  if (item.type === "speech") {
    const visibleActive = isViewingActiveSession();
    if (visibleActive && !item._chatRendered) {
      item._chatRendered = true;
      appendChatMessage("assistant", item.text);
    }
    state.advancing = false;
    if (item.audio_url) {
      await playAudio(item.audio_url, item, "speech");
    } else {
      await speakWithWebSpeech(item.text);
    }
    reportPlaybackEvent("speech_played", item, { reason: item.role || "speech" });
    markQueueItemPlayed(item);
    await showNext();
  } else if (item.type === "song") {
    const visibleActive = isViewingActiveSession();
    if (visibleActive) {
      appendSongMessage(item, progress);
      renderSongItem(item, progress);
    }
    reportPlaybackEvent("song_started", item, { reason: "visible_song_rendered" });
    state.advancing = false;
    if (item.audio_url) {
      const result = visibleActive ? await playVisibleAudio(item) : await playAudio(item.audio_url, item, "song");
      if (result?.ok) {
        reportPlaybackEvent("song_ended", item, result);
        markQueueItemPlayed(item);
        settleSongMessage(item);
        await showNext();
      } else {
        reportPlaybackEvent("song_error", item, result || { reason: "audio_error" });
        markQueueItemPlayed(item);
        settleSongMessage(item);
        await showNext();
      }
    } else {
      reportPlaybackEvent("song_error", item, { reason: "no_audio_url" });
      state.songTimer = setTimeout(() => {
        markQueueItemPlayed(item);
        settleSongMessage(item);
        showNext();
      }, 2500);
    }
  }
}

function renderSongItem(item, progress) {
  if (item._playbackHost && refs.liveContent.parentNode !== item._playbackHost) {
    item._playbackHost.appendChild(refs.liveContent);
  }
  refs.liveContent.hidden = false;
  refs.liveContent.style.display = "";
  const title = escapeHtml(item.title || "");
  const artist = escapeHtml(item.artist || "");
  if (item.audio_url) {
    refs.liveContent.innerHTML = `
      <div class="playback-heading">正在播放：<strong>${title}</strong> &middot; ${artist}</div>
      <div class="song-audio-host"></div>
    `;
    refs.chatMessages.scrollTop = refs.chatMessages.scrollHeight;
    return;
  }
  refs.liveContent.innerHTML = `
    <div class="playback-heading playback-error">没有拿到真实音频：<strong>${title}</strong> &middot; ${artist}</div>
  `;
  refs.chatMessages.scrollTop = refs.chatMessages.scrollHeight;
}

async function finishQueue() {
  clearStatusMessage();
  clearPlaybackSnapshot();
  stopGlobalAudio(false);
  setState("FINISHED");
  refs.memoryPrompt.hidden = !state.memoryNote || !isViewingActiveSession();
  if (state.memoryNote && isViewingActiveSession()) {
    refs.chatMessages.appendChild(refs.memoryPrompt);
    refs.chatMessages.scrollTop = refs.chatMessages.scrollHeight;
  }
  if (state.sessionId) {
    fetch(`/api/dj/session/${state.sessionId}/finish`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ remember_preference: false }),
    }).catch(() => {});
  }
  await loadMePanel();
}

async function rememberPreference() {
  if (!state.sessionId) return;
  refs.rememberBtn.disabled = true;
  refs.skipMemoryBtn.disabled = true;
  try {
    await fetch("/api/music-style/update-confirmed", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: state.sessionId, confirmed: true }),
    });
    refs.memoryPrompt.hidden = true;
    appendChatMessage("assistant", "我记住了，这会进入你的音乐画像。", "记忆");
    await loadMePanel();
  } finally {
    refs.rememberBtn.disabled = true;
    refs.skipMemoryBtn.disabled = true;
  }
}

function skipMemory() {
  refs.memoryPrompt.hidden = true;
  appendChatMessage("assistant", "好，这次就不写进画像。", "记忆");
}

function resetPlaybackState() {
  closeStream();
  clearSongTimer();
  clearPlanPoll();
  stopGlobalAudio(true);
  state.lastAudioTime = 0;
  state.lastProgressAt = 0;
  state.runId = null;
  state.queue = [];
  state.idx = -1;
  state.currentQueueKey = "";
  state.playedQueueKeys = new Set();
  state.advancing = false;
  state.memoryNote = "";
  state.playbackBuffer = [];
  state.finalPlanReady = false;
  state.startedPlayback = false;
  state.waitingForBuffer = false;
  state.playlistReadyToShow = false;
  state.playlistAnchorEl = null;
  state.appliedSessionEventKeys = new Set();
  clearStatusMessage();
}

function resetChatDom(introText = "现在想听什么？我来给你安排。") {
  refs.chatMessages.innerHTML = `
    <article class="chat-message assistant">
      <span class="bubble-label">DJ</span>
      <div class="bubble">${escapeHtml(introText)}</div>
    </article>
  `;
  refs.liveContent.hidden = true;
  refs.liveContent.innerHTML = "";
  refs.chatMessages.appendChild(refs.liveContent);
  refs.playlistCard.hidden = true;
  refs.chatMessages.appendChild(refs.playlistCard);
  refs.memoryPrompt.hidden = true;
  refs.rememberBtn.disabled = false;
  refs.skipMemoryBtn.disabled = false;
  refs.chatMessages.appendChild(refs.memoryPrompt);
  drawPlaylist([]);
  renderBufferStatus([]);
}

async function resetConversation() {
  const wasActive = isActiveRunning();
  if (wasActive) {
    mountGlobalAudio(null, false);
    showToast("已打开新对话，当前电台仍在后台继续。");
  } else {
    state.flowId += 1;
    resetPlaybackState();
    state.sessionId = null;
    state.runId = null;
  }
  state.selectedSessionId = null;
  state.submitting = false;
  state.playlistAnchorEl = null;
  resetChatDom();
  if (!wasActive) setState("IDLE");
  refs.userInput.value = "";
  refs.userInput.focus();
  highlightActiveHistory();
}

function openMeDrawer() {
  refs.meDrawer.classList.add("is-open");
  refs.meDrawer.setAttribute("aria-hidden", "false");
  loadMePanel();
}

function closeMeDrawer() {
  refs.meDrawer.classList.remove("is-open");
  refs.meDrawer.setAttribute("aria-hidden", "true");
}

function openHistorySidebar() {
  refs.historySidebar?.classList.add("is-open");
  refs.sidebarBackdrop?.classList.add("is-open");
  if (refs.sidebarBackdrop) refs.sidebarBackdrop.hidden = false;
}

function closeHistorySidebar() {
  refs.historySidebar?.classList.remove("is-open");
  refs.sidebarBackdrop?.classList.remove("is-open");
  if (refs.sidebarBackdrop) refs.sidebarBackdrop.hidden = true;
}

function toggleHistorySidebar() {
  if (refs.historySidebar?.classList.contains("is-open")) {
    closeHistorySidebar();
  } else {
    openHistorySidebar();
  }
}

function handleDocumentClick(event) {
  if (!refs.meDrawer.classList.contains("is-open")) return;
  const target = event.target;
  if (refs.meDrawer.contains(target) || refs.meToggleBtn.contains(target)) return;
  closeMeDrawer();
}

async function loadMePanel() {
  try {
    const resp = await fetch("/api/me", { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    state.history = data.history || [];
    renderStyleKeywords(data.style_profile?.keywords || data.style_keywords || []);
    renderStyleProfile(data.style_profile || {});
    renderHistory(state.history);
  } catch (err) {
    refs.styleKeywords.textContent = "暂时无法读取。";
    refs.styleProfile.textContent = "";
    refs.historyList.textContent = "暂时无法读取。";
  }
}

function renderStyleKeywords(keywords) {
  refs.styleKeywords.innerHTML = "";
  if (!keywords.length) {
    refs.styleKeywords.textContent = "还没有关键词。";
    return;
  }
  keywords.forEach((keyword) => {
    const item = document.createElement("span");
    item.className = "keyword-pill";
    item.textContent = keyword;
    refs.styleKeywords.appendChild(item);
  });
}

function renderStyleProfile(profile) {
  refs.styleProfile.innerHTML = "";
  const cards = [];
  if (Array.isArray(profile.demand_modes) && profile.demand_modes.length) {
    cards.push(`
      <div class="style-card">
        <span>需求模式</span>
        <div class="demand-bars">
          ${profile.demand_modes.map((mode) => renderPercentRow(mode)).join("")}
        </div>
      </div>
    `);
  }
  if (Array.isArray(profile.genre_distribution) && profile.genre_distribution.length) {
    cards.push(`
      <div class="style-card">
        <span>曲风分布</span>
        <div class="demand-bars">
          ${profile.genre_distribution.map((item) => renderPercentRow(item)).join("")}
        </div>
      </div>
    `);
  }
  if (Array.isArray(profile.top_artists) && profile.top_artists.length) {
    cards.push(renderListCard("最爱歌手", profile.top_artists.slice(0, 5)));
  }
  if (Array.isArray(profile.top_songs) && profile.top_songs.length) {
    cards.push(renderListCard("最爱歌曲", profile.top_songs.slice(0, 5)));
  }
  if (Array.isArray(profile.special_preferences) && profile.special_preferences.length) {
    cards.push(renderListCard("特殊偏好", profile.special_preferences.slice(0, 4)));
  }
  if (Array.isArray(profile.confirmed_preferences) && profile.confirmed_preferences.length) {
    cards.push(`
      <div class="style-card">
        <span>最近记住</span>
        <ul class="confirmed-list">
          ${profile.confirmed_preferences.slice(-3).map((item) => `<li>${escapeHtml(item)}</li>`).join("")}
        </ul>
      </div>
    `);
  }
  refs.styleProfile.innerHTML = cards.join("");
}

function renderListCard(title, items) {
  return `
    <div class="style-card">
      <span>${escapeHtml(title)}</span>
      <ul class="confirmed-list">
        ${items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}
      </ul>
    </div>
  `;
}

function renderPercentRow(item) {
  const percent = Number(item.percent || 0);
  const width = Math.max(4, Math.min(100, percent));
  return `
    <div class="demand-row">
      <div class="demand-row-head">
        <span>${escapeHtml(item.name || "")}</span>
        <b>${Number.isFinite(percent) && percent > 0 ? `${percent}%` : ""}</b>
      </div>
      <div class="demand-track"><i style="width: ${width}%"></i></div>
    </div>
  `;
}

function renderHistory(history) {
  refs.historyList.innerHTML = "";
  if (!history.length) {
    refs.historyList.textContent = "还没有历史记录。";
    return;
  }
  history.slice(0, 16).forEach((entry) => {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "history-question";
    item.dataset.sessionId = entry.session_id || "";
    item.title = entry.user_message || "这轮没有文字输入";
    item.innerHTML = `<span class="history-question-text">${escapeHtml(entry.user_message || "这轮没有文字输入")}</span>`;
    item.addEventListener("click", () => {
      closeHistorySidebar();
      loadHistoricalSession(entry.session_id);
    });
    refs.historyList.appendChild(item);
  });
  highlightActiveHistory();
}

function archivedQueueKey(item) {
  return [
    item.type || "",
    item.position ?? "",
    item.role || "",
    item.title || "",
    item.artist || "",
    item.text || "",
  ].join("|");
}

function sortArchivedQueue(queue) {
  return [...queue].sort(compareQueueItems);
}

function addArchivedEntries(turn, entries) {
  if (!turn || !Array.isArray(entries)) return;
  const existing = new Set(turn.queue.map(archivedQueueKey));
  entries.forEach((entry) => {
    const key = archivedQueueKey(entry);
    if (!existing.has(key)) {
      turn.queue.push(entry);
      existing.add(key);
    }
  });
  turn.queue = sortArchivedQueue(turn.queue);
}

function buildHistoricalTurns(detail) {
  const messages = Array.isArray(detail.messages) ? detail.messages : [];
  const events = Array.isArray(detail.events) ? detail.events : [];
  const ackEvents = events
    .filter((event) => event.event_type === "ack_sent")
    .map((event) => event.payload || {});
  const turns = [];
  let pendingTurn = null;
  let ackIndex = 0;

  messages.forEach((msg) => {
    if (msg.role === "user") {
      pendingTurn = {
        user: msg.content || "",
        ack: "",
        runId: "",
        queue: [],
        interrupted: false,
      };
      turns.push(pendingTurn);
    } else if (msg.role === "assistant_ack") {
      if (!pendingTurn) {
        pendingTurn = { user: "", ack: "", runId: "", queue: [], interrupted: false };
        turns.push(pendingTurn);
      }
      pendingTurn.ack = msg.content || "";
      const matchedIndex = ackEvents.findIndex((event, index) => (
        index >= ackIndex
        && (!pendingTurn.ack || event.instant_reply === pendingTurn.ack)
      ));
      const event = matchedIndex >= 0 ? ackEvents[matchedIndex] : ackEvents[ackIndex];
      if (event) {
        pendingTurn.runId = event.run_id || "";
        ackIndex = (matchedIndex >= 0 ? matchedIndex : ackIndex) + 1;
      }
      pendingTurn = null;
    }
  });

  const turnsByRun = new Map(turns.filter((turn) => turn.runId).map((turn) => [turn.runId, turn]));
  events.forEach((event) => {
    const payload = event.payload || {};
    const runId = payload.run_id || "";
    if (!runId) return;
    let turn = turnsByRun.get(runId);
    if (!turn && event.event_type === "ack_sent") {
      turn = { user: "", ack: payload.instant_reply || "", runId, queue: [], interrupted: false };
      turns.push(turn);
      turnsByRun.set(runId, turn);
    }
    if (!turn) return;
    if (event.event_type === "slot_ready" || event.event_type === "closing_ready") {
      addArchivedEntries(turn, payload.queue_entries || []);
    } else if (event.event_type === "run_interrupted") {
      turn.interrupted = true;
    }
  });

  const plan = detail.plan || {};
  const planRunId = plan.run_id || "";
  if (planRunId && Array.isArray(plan.live_queue)) {
    const turn = turnsByRun.get(planRunId);
    if (turn && !turn.queue.length) {
      addArchivedEntries(turn, plan.live_queue);
    }
  }
  const experiencedByRun = new Map();
  (Array.isArray(detail.playback_events) ? detail.playback_events : []).forEach((event) => {
    const payload = event.payload || {};
    const runId = payload.run_id || "";
    if (!runId) return;
    if (!experiencedByRun.has(runId)) experiencedByRun.set(runId, new Set());
    const keys = experiencedByRun.get(runId);
    if (event.event_type === "song_started" || event.event_type === "song_ended") {
      keys.add(["song", payload.position ?? "", payload.title || "", payload.artist || ""].join("|"));
    } else if (event.event_type === "speech_played") {
      keys.add(["speech", payload.position ?? "", payload.reason || "", payload.text || ""].join("|"));
    }
  });
  turns.forEach((turn) => {
    if (!turn.interrupted) return;
    const experienced = experiencedByRun.get(turn.runId) || new Set();
    turn.queue = turn.queue.filter((item) => {
      if (item.type === "song") {
        return experienced.has(["song", item.position ?? "", item.title || "", item.artist || ""].join("|"));
      }
      if (item.type === "speech") {
        return experienced.has(["speech", item.position ?? "", item.role || "", item.text || ""].join("|"));
      }
      return false;
    });
  });
  return turns;
}

function highlightActiveHistory() {
  document.querySelectorAll(".history-question").forEach((btn) => {
    btn.classList.toggle("is-active", Boolean(state.selectedSessionId) && btn.dataset.sessionId === state.selectedSessionId);
  });
}

async function loadHistoricalSession(sessionId) {
  if (!sessionId) return;
  if (state.sessionId && sessionId === state.sessionId && isActiveRunning()) {
    renderActiveSessionView();
    closeHistorySidebar();
    highlightActiveHistory();
    return;
  }
  const hadActiveRun = isActiveRunning();
  if (hadActiveRun) {
    mountGlobalAudio(null, false);
  } else {
    setState("ARRANGING");
    resetPlaybackState();
    state.sessionId = null;
    state.runId = null;
  }
  resetChatDom();
  try {
    const resp = await fetch(`/api/dj/session/${encodeURIComponent(sessionId)}`, { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const detail = await resp.json();
    state.selectedSessionId = detail.session_id;
    const turns = buildHistoricalTurns(detail);
    resetChatDom();
    if (!turns.length) {
      appendChatMessage("assistant", "这段历史里还没有对话内容。");
    }
    turns.forEach((turn) => {
      if (turn.user) appendChatMessage("user", turn.user);
      if (turn.ack) appendChatMessage("assistant", turn.ack, "即时回复");
      const status = turn.interrupted ? "已中断" : "已更新";
      appendArchivedPlaylist(turn.queue, "本轮歌单", status);
      turn.queue.forEach((item) => {
        if (item.type === "speech") {
          appendChatMessage("assistant", item.text || "");
        } else if (item.type === "song") {
          appendArchivedSongMessage(item);
        }
      });
    });

    const latestTurnWithQueue = [...turns].reverse().find((turn) => turn.queue.length);
    const plan = detail.plan || {};
    if (!hadActiveRun) {
      state.sessionId = detail.session_id;
      state.runId = latestTurnWithQueue?.runId || plan.run_id || null;
      state.queue = latestTurnWithQueue?.queue || [];
      state.playbackBuffer = Array.isArray(plan.playback_buffer) ? plan.playback_buffer : [];
      state.memoryNote = plan.memory_note || "";
      state.finalPlanReady = state.queue.length > 0;
      state.playlistReadyToShow = false;
    }
    refs.liveContent.hidden = true;
    refs.liveContent.innerHTML = "";
    refs.liveContent.style.display = "none";
    refs.playlistCard.hidden = true;
    refs.memoryPrompt.hidden = true;
    [refs.liveContent, refs.playlistCard, refs.memoryPrompt].forEach((node) => {
      if (node.parentNode !== refs.chatMessages) {
        refs.chatMessages.appendChild(node);
      } else {
        refs.chatMessages.appendChild(node);
      }
    });
    if (!hadActiveRun) setState("IDLE");
    refs.userInput.focus();
    highlightActiveHistory();
  } catch (err) {
    resetChatDom(`读取这段历史失败：${err.message}`);
    if (!hadActiveRun) {
      state.selectedSessionId = null;
      setState("IDLE");
    }
    highlightActiveHistory();
  }
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function escapeAttribute(value) {
  return escapeHtml(value);
}

async function handleManualNext() {
  await showNext();
}

window.addEventListener("beforeunload", () => {
  savePlaybackSnapshot();
  closeStream();
  clearSongTimer();
  clearPlanPoll();
  clearPlaybackWatchdog();
  releasePlaybackWakeLock();
});
refs.sendBtn.addEventListener("click", startRadio);
if (refs.newChatBtn) refs.newChatBtn.addEventListener("click", () => {
  resetConversation().catch(() => {});
});
if (refs.nextBtn) refs.nextBtn.addEventListener("click", handleManualNext);
if (refs.sidebarToggleBtn) refs.sidebarToggleBtn.addEventListener("click", toggleHistorySidebar);
if (refs.sidebarBackdrop) refs.sidebarBackdrop.addEventListener("click", closeHistorySidebar);
document.addEventListener("visibilitychange", recoverPlaybackAfterVisibilityChange);
window.addEventListener("pageshow", recoverPlaybackAfterVisibilityChange);
refs.userInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    startRadio();
  }
});
refs.rememberBtn.addEventListener("click", rememberPreference);
refs.skipMemoryBtn.addEventListener("click", skipMemory);
refs.meToggleBtn.addEventListener("click", openMeDrawer);
refs.meCloseBtn.addEventListener("click", closeMeDrawer);
document.addEventListener("click", handleDocumentClick);
setupGlobalAudioEvents();
setupMediaSessionActions();
initializeChatTemplates();
loadMePanel();


