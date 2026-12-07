import { CustomSelect } from "./custom-select.js?v=1.0.0";

const state = {
  bridge: null,
  context: {},
  pluginInfo: {},
  attachmentCache: null,
  accounts: [],
  accountId: "",
  folders: [],
  folder: "",
  messages: [],
  nextCursor: "",
  hasMore: false,
  selectedUid: null,
  activeTab: "mailbox",
  drafts: [],
  draftFilterStatus: "",
  draft: null,
  draftDirty: false,
  draftBusy: false,
  draftSession: 0,
  draftAttachments: [],
  replyPrefill: null,
  detailFolderSelect: null,
};

const $ = (selector) => document.querySelector(selector);

const elements = {
  sidebar: $("#sidebar"),
  navToggle: $("#nav-toggle"),
  navClose: $("#nav-close"),
  navScrim: $("#mobile-nav-scrim"),
  composeButton: $("#compose-button"),
  draftsBadge: $("#drafts-badge"),
  accountList: $("#account-list"),
  folderList: $("#folder-list"),
  refreshFolders: $("#refresh-folders-button"),
  newFolder: $("#new-folder-button"),
  bridgeUser: $("#bridge-user"),
  pageTitle: $("#page-title"),
  pageSubtitle: $("#page-subtitle"),
  mobileAccount: $("#mobile-account"),
  mobileFolder: $("#mobile-folder"),
  runtimeState: $("#runtime-state"),
  syncButton: $("#sync-button"),
  accountHealth: $("#account-health"),
  attachmentCacheStatus: $("#attachment-cache-status"),
  mailSearch: $("#mail-search"),
  mailSince: $("#mail-since"),
  searchButton: $("#search-button"),
  syncWarning: $("#sync-warning"),
  messageList: $("#message-list"),
  loadMore: $("#load-more-button"),
  messageDetail: $("#message-detail"),
  draftStatusFilter: $("#draft-status-filter"),
  newDraftButton: $("#new-draft-button"),
  draftList: $("#draft-list"),
  draftHeading: $("#draft-heading"),
  draftSourceBadge: $("#draft-source-badge"),
  draftStatus: $("#draft-status"),
  botReviewBanner: $("#bot-review-banner"),
  draftErrorBanner: $("#draft-error-banner"),
  draftAccount: $("#draft-account"),
  draftTo: $("#draft-to"),
  draftCc: $("#draft-cc"),
  draftBcc: $("#draft-bcc"),
  draftSubject: $("#draft-subject"),
  draftBody: $("#draft-body"),
  saveDraft: $("#save-draft-button"),
  approveDraft: $("#approve-draft-button"),
  sendDraft: $("#send-draft-button"),
  deleteDraft: $("#delete-draft-button"),
  attachmentDropzone: $("#attachment-dropzone"),
  draftAttachments: $("#draft-attachments"),
  draftAttachmentTotal: $("#draft-attachment-total"),
  addAttachment: $("#add-attachment-button"),
  attachmentInput: $("#draft-attachment-input"),
  attachmentProgress: $("#attachment-progress"),
  accountsCacheText: $("#accounts-cache-text"),
  accountsModePill: $("#accounts-mode-pill"),
  accountsCacheBar: $("#accounts-cache-bar"),
  accountsGrid: $("#accounts-grid"),
  snackbar: $("#snackbar"),
};

const selects = {
  mobileAccount: null,
  mobileFolder: null,
  draftStatusFilter: null,
  draftAccount: null,
};

function formatBytes(value) {
  const size = Math.max(0, Number(value) || 0);
  if (size < 1024) return `${size} B`;
  if (size < 1024 ** 2) return `${(size / 1024).toFixed(1)} KiB`;
  if (size < 1024 ** 3) return `${(size / 1024 ** 2).toFixed(1)} MiB`;
  return `${(size / 1024 ** 3).toFixed(2)} GiB`;
}

function formatDate(timestamp, fallback = "") {
  if (!timestamp) return fallback || "未知时间";
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(timestamp * 1000));
}

function draftStatusLabel(status) {
  return (
    {
      editing: "编辑中",
      pending_review: "待审核",
      approved: "已审核",
      sending: "发送中",
      sent: "已发送",
      failed: "发送失败",
      cancelled: "已取消",
    }[status] ||
    status ||
    "未保存"
  );
}

function unwrap(response) {
  if (response?.status === "error" || response?.success === false) {
    throw new Error(response.message || response.error || "请求失败");
  }
  if (response?.status === "ok" && Object.hasOwn(response, "data")) return response.data;
  if (response?.success === true && Object.hasOwn(response, "data")) return response.data;
  return response || {};
}

async function apiGet(path, params = {}) {
  return unwrap(await state.bridge.apiGet(path, params));
}

async function apiPost(path, body = {}) {
  return unwrap(await state.bridge.apiPost(path, body));
}

function setBusy(button, busy, label = "处理中…") {
  if (!button) return;
  if (busy) {
    button.dataset.previousText = button.textContent;
    button.textContent = label;
    button.disabled = true;
  } else {
    if (button.dataset.previousText) button.textContent = button.dataset.previousText;
    button.disabled = false;
  }
}

let snackbarTimer;
function showSnackbar(message, type = "info") {
  const node = elements.snackbar;
  node.textContent = String(message || "");
  node.className = `snackbar${type === "error" ? " error" : type === "success" ? " success" : ""}`;
  clearTimeout(snackbarTimer);
  snackbarTimer = setTimeout(() => node.classList.add("hidden"), 4200);
}

function emptyNode(text, className = "empty-list") {
  const node = document.createElement("div");
  node.className = className;
  node.textContent = text;
  return node;
}

function prepareModal(modal, dismiss, focusTarget) {
  clearTimeout(snackbarTimer);
  elements.snackbar.classList.add("hidden");
  const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  const onKeydown = (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      dismiss();
    }
  };
  const onBackdrop = (event) => {
    if (event.target === modal) dismiss();
  };
  document.body.classList.add("modal-open");
  modal.classList.remove("hidden");
  document.addEventListener("keydown", onKeydown);
  modal.addEventListener("click", onBackdrop);
  requestAnimationFrame(() => focusTarget?.focus());
  return () => {
    document.body.classList.remove("modal-open");
    modal.classList.add("hidden");
    document.removeEventListener("keydown", onKeydown);
    modal.removeEventListener("click", onBackdrop);
    opener?.focus();
  };
}

function confirmAction(title, message, confirmLabel = "确认", { destructive = false } = {}) {
  const modal = $("#modal");
  const confirm = $("#modal-confirm");
  const cancel = $("#modal-cancel");
  $("#modal-title").textContent = title;
  $("#modal-message").textContent = message;
  confirm.textContent = confirmLabel;
  confirm.className = `button ${destructive ? "danger solid" : "primary"}`;
  return new Promise((resolve) => {
    let cleanup = () => {};
    const finish = (value) => {
      confirm.onclick = null;
      cancel.onclick = null;
      cleanup();
      resolve(value);
    };
    cleanup = prepareModal(modal, () => finish(false), cancel);
    confirm.onclick = () => finish(true);
    cancel.onclick = () => finish(false);
  });
}

function currentAccount() {
  return state.accounts.find((item) => item.account_id === state.accountId);
}

function setSelectedMessage(uid) {
  state.selectedUid = uid;
  document.body.classList.toggle("mobile-detail-open", uid !== null);
}

function returnToMessageList() {
  setSelectedMessage(null);
  renderMessageList();
  elements.messageDetail.className = "card detail-panel empty-state";
  const icon = document.createElement("div");
  icon.className = "empty-icon";
  icon.setAttribute("aria-hidden", "true");
  icon.textContent = "✉";
  const h2 = document.createElement("h2");
  h2.textContent = "选择一封邮件";
  const p = document.createElement("p");
  p.textContent = "点击左侧列表阅读正文，支持回复、转发、下载附件与文件夹整理。";
  elements.messageDetail.replaceChildren(icon, h2, p);
}

function setMobileNavigation(open) {
  const isOpen = Boolean(open);
  document.body.classList.toggle("nav-open", isOpen);
  elements.navToggle.setAttribute("aria-expanded", String(isOpen));
  elements.sidebar.setAttribute("aria-hidden", String(!isOpen && window.innerWidth <= 960));
  elements.navScrim.classList.toggle("hidden", !isOpen);
  if (isOpen) requestAnimationFrame(() => elements.navClose.focus());
}

function applyTheme(context = {}) {
  const theme =
    typeof context.isDark === "boolean"
      ? context.isDark
        ? "dark"
        : "light"
      : context.theme || context.colorScheme;
  if (theme === "dark" || theme === "light") {
    document.documentElement.dataset.theme = theme;
  }
}

function applyContext(context = {}) {
  state.context = context || {};
  applyTheme(state.context);
  if (state.bridge?.t) {
    document.title = state.bridge.t("views.mailbox.title", "邮件中心");
  }
  if (state.context?.username) {
    elements.bridgeUser.textContent = state.context.username;
  }
}

function renderAccountHealth() {
  const account = currentAccount();
  if (!account) {
    elements.accountHealth.textContent = "尚未配置可用邮箱账户，请前往插件配置页添加。";
    return;
  }
  const status = account.runtime_status || {};
  const parts = [`当前账户：${account.name}`];
  if (status.last_success_at) {
    parts.push(`最近同步 ${new Date(status.last_success_at * 1000).toLocaleTimeString()}`);
  }
  if (status.consecutive_failures) {
    parts.push(`连续失败 ${status.consecutive_failures} 次`);
  }
  if (status.next_retry_at > Date.now() / 1000) {
    parts.push(`下次重试 ${new Date(status.next_retry_at * 1000).toLocaleTimeString()}`);
  }
  if (account.index) {
    parts.push(
      account.index.history_complete
        ? `已索引 ${account.index.active || 0} 封（历史完整）`
        : `已索引 ${account.index.active || 0} 封（历史回填中）`
    );
  }
  elements.accountHealth.textContent = parts.join(" · ");
}

async function loadOverview() {
  const data = await apiGet("overview");
  state.pluginInfo = data.plugin || {};
  state.attachmentCache = data.attachment_cache || null;
  state.accounts = data.accounts || [];
  if (!state.accountId || !state.accounts.some((item) => item.account_id === state.accountId)) {
    state.accountId =
      state.accounts.find((item) => item.query_enabled)?.account_id ||
      state.accounts[0]?.account_id ||
      "";
  }
  renderAccounts();
  renderDraftAccountOptions();
  renderAccountsOverview();

  const enabled = Boolean(state.pluginInfo.index_enabled);
  elements.runtimeState.textContent = enabled
    ? `${state.accounts.length} 个账户 · 索引就绪`
    : "本地索引不可用";
  elements.runtimeState.className = `status-chip ${enabled ? "ok" : "error"}`;

  const cache = state.attachmentCache;
  elements.attachmentCacheStatus.textContent = cache
    ? `附件缓存 ${formatBytes(cache.total_bytes)} / ${formatBytes(cache.max_total_bytes)} · 保留 ${cache.retention_days} 天`
    : "";
}

function renderAccounts() {
  elements.accountList.replaceChildren();
  elements.mobileAccount.replaceChildren();
  if (!state.accounts.length) {
    elements.accountList.append(emptyNode("暂无已启用账户"));
    selects.mobileAccount?.sync();
    renderAccountHealth();
    return;
  }
  for (const account of state.accounts) {
    if (account.query_enabled) {
      const option = document.createElement("option");
      option.value = account.account_id;
      option.textContent = account.name;
      elements.mobileAccount.append(option);
    }
    const button = document.createElement("button");
    button.type = "button";
    button.className = `sidebar-item${account.account_id === state.accountId ? " active" : ""}`;
    const name = document.createElement("strong");
    const dot = document.createElement("span");
    const ok = account.runtime_status?.ok;
    dot.className = `status-dot${ok === false ? " off" : ok === undefined || ok === null ? " idle" : ""}`;
    name.append(dot, document.createTextNode(account.name));
    const meta = document.createElement("small");
    meta.textContent = `${account.account_id} · ${account.index?.active || 0} 封`;
    button.append(name, meta);
    button.disabled = !account.query_enabled;
    if (!account.query_enabled) button.title = "该账户的查询功能已关闭";
    button.onclick = async () => {
      state.accountId = account.account_id;
      state.folder = "";
      setSelectedMessage(null);
      setMobileNavigation(false);
      renderAccounts();
      await loadFolders();
      if (state.activeTab !== "mailbox") await switchTab("mailbox");
      await loadMessages(true);
    };
    elements.accountList.append(button);
  }
  elements.mobileAccount.value = state.accountId;
  selects.mobileAccount?.sync();
  renderAccountHealth();
}

async function loadFolders(refresh = false) {
  if (!state.accountId) {
    state.folders = [];
    renderFolders();
    return;
  }
  if (refresh) {
    await apiPost("folders/refresh", { account_id: state.accountId });
  }
  const data = await apiGet("folders", { account_id: state.accountId });
  if (data.warning) showSnackbar(data.warning, "error");
  state.folders = (data.items || []).filter((item) => item.selectable);
  if (!state.folder || !state.folders.some((item) => item.name === state.folder)) {
    state.folder =
      state.folders.find((item) => item.name === data.primary_folder)?.name ||
      state.folders[0]?.name ||
      data.primary_folder ||
      "INBOX";
  }
  renderFolders();
}

function renderFolders() {
  elements.folderList.replaceChildren();
  elements.mobileFolder.replaceChildren();
  if (!state.folders.length) {
    elements.folderList.append(emptyNode("暂无文件夹"));
    selects.mobileFolder?.sync();
    return;
  }
  for (const folder of state.folders) {
    const option = document.createElement("option");
    option.value = folder.name;
    option.textContent = folder.display_name || folder.name;
    elements.mobileFolder.append(option);

    const button = document.createElement("button");
    button.type = "button";
    button.className = `sidebar-item${folder.name === state.folder ? " active" : ""}`;
    const name = document.createElement("strong");
    name.textContent = folder.display_name || folder.name;
    const meta = document.createElement("small");
    meta.textContent = `${folder.name} · ${folder.stats?.active || 0} 封`;
    button.append(name, meta);
    button.onclick = async () => {
      state.folder = folder.name;
      setSelectedMessage(null);
      setMobileNavigation(false);
      renderFolders();
      if (state.activeTab !== "mailbox") await switchTab("mailbox");
      await loadMessages(true);
    };
    elements.folderList.append(button);
  }
  elements.mobileFolder.value = state.folder;
  selects.mobileFolder?.sync();
}

function renderDraftAccountOptions() {
  const current = elements.draftAccount.value;
  elements.draftAccount.replaceChildren();
  const sendable = state.accounts.filter((item) => item.send_enabled);
  for (const account of sendable) {
    const option = document.createElement("option");
    option.value = account.account_id;
    option.textContent = `${account.name} (${account.account_id})`;
    elements.draftAccount.append(option);
  }
  if (sendable.some((item) => item.account_id === current)) {
    elements.draftAccount.value = current;
  } else if (sendable.some((item) => item.account_id === state.accountId)) {
    elements.draftAccount.value = state.accountId;
  } else if (sendable.length) {
    elements.draftAccount.value = sendable[0].account_id;
  }
  selects.draftAccount?.sync();
}

/* ---------- 收件箱列表与详情 ---------- */

async function loadMessages(reset = true) {
  if (!state.accountId) {
    elements.messageList.replaceChildren(emptyNode("没有可查询的邮箱账户。"));
    return;
  }
  if (reset) {
    state.messages = [];
    state.nextCursor = "";
    elements.messageList.replaceChildren(emptyNode("正在读取本地索引…", "loading"));
  }
  try {
    const data = await apiGet("messages", {
      account_id: state.accountId,
      folder: state.folder,
      q: elements.mailSearch.value.trim(),
      since: elements.mailSince.value,
      cursor: reset ? "" : state.nextCursor,
      limit: 50,
    });
    state.messages = reset ? data.items || [] : state.messages.concat(data.items || []);
    state.nextCursor = data.next_cursor || "";
    state.hasMore = Boolean(data.has_more);
    const selectedFolder = state.folders.find((item) => item.name === state.folder);
    if (selectedFolder && data.index) {
      selectedFolder.stats = data.index;
      renderFolders();
    }
    elements.syncWarning.textContent = data.sync_warning || "";
    elements.syncWarning.classList.toggle("hidden", !data.sync_warning);
    renderMessageList();
  } catch (error) {
    elements.messageList.replaceChildren(emptyNode(error.message));
    showSnackbar(error.message, "error");
  }
}

function renderMessageList() {
  elements.messageList.replaceChildren();
  if (!state.messages.length) {
    elements.messageList.append(emptyNode("当前条件下没有邮件。"));
  }
  for (const message of state.messages) {
    const item = document.createElement("div");
    item.className = `message-item${message.uid === state.selectedUid ? " active" : ""}`;
    item.tabIndex = 0;
    item.setAttribute("role", "button");

    const meta = document.createElement("div");
    meta.className = "message-meta";
    const sender = document.createElement("span");
    sender.className = "message-sender";
    sender.textContent = message.from_name || message.from_addr || "未知发件人";
    const date = document.createElement("time");
    date.textContent = formatDate(message.date_ts, message.date_text);
    meta.append(sender, date);

    const subject = document.createElement("div");
    subject.className = "message-subject";
    subject.textContent = message.subject || "(无主题)";

    const flags = document.createElement("div");
    flags.className = "message-flags";
    const normalFlags = document.createElement("span");
    normalFlags.textContent = `UID ${message.uid}${message.has_attachments ? " · 📎 附件" : ""}${message.body_cached ? " · 已缓存" : ""}`;
    flags.append(normalFlags);

    if (["changed", "deleted"].includes(message.verificationStatus)) {
      const stale = document.createElement("span");
      stale.className = "message-stale";
      stale.textContent =
        message.verificationStatus === "deleted" ? "云端已删除或移动" : "云端内容已变化";
      const refresh = document.createElement("button");
      refresh.type = "button";
      refresh.className = "message-refresh";
      refresh.textContent = "刷新";
      refresh.onclick = (event) => refreshValidatedMessage(event, message);
      flags.append(stale, refresh);
    }

    item.append(meta, subject, flags);
    item.onclick = () => openMessage(message.uid);
    item.onkeydown = (event) => {
      if (event.target === item && (event.key === "Enter" || event.key === " ")) {
        event.preventDefault();
        openMessage(message.uid);
      }
    };
    elements.messageList.append(item);
  }
  elements.loadMore.classList.toggle("hidden", !state.hasMore);
}

async function openMessage(uid) {
  const accountId = state.accountId;
  const folder = state.folder;
  setSelectedMessage(uid);
  renderMessageList();
  elements.messageDetail.className = "card detail-panel";

  const indexed = state.messages.find((item) => item.uid === uid);
  if (indexed?.body_cached) {
    try {
      const cached = await apiGet("message/cached", { account_id: accountId, folder, uid });
      if (state.accountId !== accountId || state.folder !== folder || state.selectedUid !== uid) {
        return;
      }
      renderMessageDetail(cached);
      void verifyCachedMessage(cached);
      return;
    } catch (_error) {
      // 缓存可能已被淘汰，回退实时 IMAP 读取
    }
  }

  elements.messageDetail.replaceChildren(emptyNode("正在从云端读取正文…", "loading"));
  try {
    const message = await apiGet("message", { account_id: accountId, folder, uid });
    if (state.accountId !== accountId || state.folder !== folder) return;
    const current = state.messages.find((item) => item.uid === uid);
    if (current && message.body_cached) {
      current.body_cached = true;
      current.body_truncated = Boolean(message.body_truncated);
      renderMessageList();
    }
    if (state.selectedUid !== uid) return;
    renderMessageDetail(message);
  } catch (error) {
    if (state.selectedUid !== uid) return;
    returnToMessageList();
    showSnackbar(error.message, "error");
    await loadMessages(true);
  }
}

async function verifyCachedMessage(message) {
  try {
    const result = await apiPost("message/verify", {
      account_id: message.account_id,
      folder: message.folder,
      uid: message.uid,
    });
    if (state.accountId !== message.account_id || state.folder !== message.folder) return;
    const indexed = state.messages.find((item) => item.uid === message.uid);
    if (indexed) indexed.verificationStatus = result.verification_status;
    renderMessageList();
    if (state.selectedUid !== message.uid) return;
    const banner = $("#detail-verification");
    if (!banner) return;
    if (["changed", "deleted"].includes(result.verification_status)) {
      banner.className = "detail-banner stale";
      banner.textContent = `${result.message} 当前仍显示打开时的缓存，可点击列表中的“刷新”。`;
    } else {
      banner.className = "detail-banner verified";
      banner.textContent = result.verification_cached
        ? "云端状态已校验（冷却期内复用校验结果）。"
        : "已在后台完成云端状态校验，内容一致。";
    }
  } catch (error) {
    if (state.selectedUid !== message.uid) return;
    const banner = $("#detail-verification");
    if (banner) {
      banner.className = "detail-banner";
      banner.textContent = `后台云端校验暂时失败：${error.message}`;
    }
  }
}

async function refreshValidatedMessage(event, message) {
  event.stopPropagation();
  const status = message.verificationStatus;
  await loadMessages(true);
  const stillExists = state.messages.some((item) => item.uid === message.uid);
  if (status === "changed" && stillExists) {
    await openMessage(message.uid);
  } else if (!stillExists && state.selectedUid === message.uid) {
    returnToMessageList();
    showSnackbar("该邮件已不在当前云端文件夹中。", "error");
  }
}

function renderMessageDetail(message) {
  state.detailFolderSelect?.destroy();
  state.detailFolderSelect = null;
  elements.messageDetail.replaceChildren();

  const back = document.createElement("button");
  back.className = "button secondary compact detail-back-button";
  back.type = "button";
  back.textContent = "← 返回列表";
  back.onclick = returnToMessageList;

  const title = document.createElement("h2");
  title.className = "detail-subject";
  title.textContent = message.subject || "(无主题)";

  const meta = document.createElement("div");
  meta.className = "detail-meta";
  const sender = message.from_name
    ? `${message.from_name} <${message.from_addr}>`
    : message.from_addr || "未知发件人";
  const line1 = document.createElement("div");
  const senderLabel = document.createElement("strong");
  senderLabel.textContent = "发件人：";
  line1.append(senderLabel, document.createTextNode(sender));
  const line2 = document.createElement("div");
  const dateLabel = document.createElement("strong");
  dateLabel.textContent = "时间：";
  line2.append(
    dateLabel,
    document.createTextNode(`${message.date || "未知"} · 文件夹 ${message.folder} · UID ${message.uid}`)
  );
  meta.append(line1, line2);

  const actions = document.createElement("div");
  actions.className = "detail-actions";

  const canSend = Boolean(currentAccount()?.send_enabled);
  const reply = document.createElement("button");
  reply.type = "button";
  reply.className = "button primary compact";
  reply.textContent = "回复邮件";
  reply.disabled = !canSend;
  reply.onclick = () => startReply(message);

  const forward = document.createElement("button");
  forward.type = "button";
  forward.className = "button secondary compact";
  forward.textContent = "转发邮件";
  forward.disabled = !canSend;
  forward.onclick = () => startForward(message);

  const refreshBtn = document.createElement("button");
  refreshBtn.type = "button";
  refreshBtn.className = "button secondary compact";
  refreshBtn.textContent = "重新读取云端";
  refreshBtn.onclick = async () => {
    setBusy(refreshBtn, true, "读取中…");
    try {
      const fresh = await apiGet("message", {
        account_id: message.account_id,
        folder: message.folder,
        uid: message.uid,
      });
      renderMessageDetail(fresh);
      showSnackbar("已重新读取云端最新正文", "success");
    } catch (error) {
      showSnackbar(error.message, "error");
    } finally {
      setBusy(refreshBtn, false);
    }
  };

  actions.append(reply, forward, refreshBtn);
  elements.messageDetail.append(back, title, meta, actions);

  if (message.from_cache) {
    const verification = document.createElement("div");
    verification.id = "detail-verification";
    verification.className = "detail-banner";
    verification.textContent = "已立即显示本地缓存，正在后台校验云端状态…";
    elements.messageDetail.append(verification);
  }

  if (message.body_truncated) {
    const banner = document.createElement("div");
    banner.className = "detail-banner stale";
    banner.textContent = "正文已按插件配置的最大显示字符数截断。";
    elements.messageDetail.append(banner);
  }

  if (currentAccount()?.organize_enabled && state.folders.length > 1) {
    const folderActions = document.createElement("div");
    folderActions.className = "folder-actions";
    const target = document.createElement("select");
    target.setAttribute("aria-label", "目标文件夹");
    for (const folder of state.folders.filter((item) => item.name !== message.folder)) {
      const option = document.createElement("option");
      option.value = folder.name;
      option.textContent = folder.display_name || folder.name;
      target.append(option);
    }
    const copy = document.createElement("button");
    copy.type = "button";
    copy.className = "button secondary compact";
    copy.textContent = "复制到文件夹";
    copy.onclick = () => transferCurrentMessage(message, target.value, false, copy);

    const move = document.createElement("button");
    move.type = "button";
    move.className = "button secondary compact";
    move.textContent = "移动到文件夹";
    move.onclick = () => transferCurrentMessage(message, target.value, true, move);

    folderActions.append(target, copy, move);
    elements.messageDetail.append(folderActions);
    state.detailFolderSelect = new CustomSelect(target, { placeholder: "选择目标文件夹" });
  }

  if (message.has_attachments) {
    const attachments = document.createElement("section");
    attachments.className = "attachment-section";
    attachments.setAttribute("aria-label", "邮件附件");
    elements.messageDetail.append(attachments);
    void loadMessageAttachments(message, attachments);
  }

  const body = document.createElement("div");
  body.className = "detail-body";
  body.textContent = message.body || "（无可显示的纯文本正文）";
  elements.messageDetail.append(body);
}

function attachmentRow(item) {
  const row = document.createElement("div");
  row.className = "attachment-row";
  const info = document.createElement("div");
  info.className = "attachment-info";
  const name = document.createElement("strong");
  name.textContent = item.filename || "未命名附件";
  name.title = name.textContent;
  const meta = document.createElement("small");
  meta.textContent = item.missing
    ? "文件不可用，请移除后重新添加"
    : `${item.content_type || "文件"} · ${formatBytes(item.size_bytes)}`;
  info.append(name, meta);
  row.append(info);
  return row;
}

async function downloadAttachment(endpoint, params, filename, button) {
  if (button.disabled) return;
  setBusy(button, true, "下载中…");
  try {
    if (!state.bridge.download) throw new Error("当前宿主不支持附件下载，请升级 AstrBot。");
    await state.bridge.download(endpoint, params, filename);
    showSnackbar("附件已交给浏览器下载", "success");
  } catch (error) {
    showSnackbar(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

async function stageAttachmentToDraft(message, item, button) {
  if (button.disabled) return;
  setBusy(button, true, "转存中…");
  try {
    const record = await apiPost("message/attachment/stage", {
      account_id: message.account_id,
      folder: message.folder,
      uid: message.uid,
      part_id: item.part_id,
    });
    await switchTab("drafts");
    if (
      state.draft &&
      (state.draft.account_id !== message.account_id ||
        ["sending", "sent", "cancelled"].includes(state.draft.status))
    ) {
      await newDraft({ account_id: message.account_id });
    } else if (!state.draft) {
      elements.draftAccount.value = message.account_id;
      selects.draftAccount?.sync();
    }
    if (!state.draftAttachments.some((entry) => entry.attachment_id === record.attachment_id)) {
      state.draftAttachments.push(record);
      state.draftDirty = true;
      renderDraftAttachments();
      renderDraftStatus();
    }
    showSnackbar(`已将“${record.filename}”添加到当前草稿`, "success");
  } catch (error) {
    showSnackbar(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

async function loadMessageAttachments(message, container) {
  container.replaceChildren(emptyNode("正在读取附件清单…"));
  try {
    const params = { account_id: message.account_id, folder: message.folder, uid: message.uid };
    const data = await apiGet("message/attachments", params);
    if (!container.isConnected) return;
    const head = document.createElement("div");
    head.className = "attachment-heading";
    const title = document.createElement("strong");
    title.textContent = `邮件附件 · ${(data.items || []).length} 个`;
    head.append(title);
    container.replaceChildren(head);

    if (!data.items?.length) {
      container.append(emptyNode("没有可下载的附件。"));
      return;
    }
    const list = document.createElement("div");
    list.className = "attachment-list";
    const canSend = Boolean(currentAccount()?.send_enabled);
    for (const item of data.items) {
      const row = attachmentRow(item);
      const actions = document.createElement("div");
      actions.className = "attachment-actions";

      const download = document.createElement("button");
      download.type = "button";
      download.className = "button secondary compact";
      download.textContent = "下载";
      download.onclick = () =>
        downloadAttachment(
          "message/attachment/download",
          { ...params, part_id: item.part_id },
          item.filename,
          download
        );
      actions.append(download);

      if (canSend) {
        const attachBtn = document.createElement("button");
        attachBtn.type = "button";
        attachBtn.className = "button ghost compact";
        attachBtn.textContent = "转存到草稿";
        attachBtn.onclick = () => stageAttachmentToDraft(message, item, attachBtn);
        actions.append(attachBtn);
      }
      row.append(actions);
      list.append(row);
    }
    container.append(list);
  } catch (error) {
    if (!container.isConnected) return;
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "button secondary compact";
    retry.textContent = "重试读取附件";
    retry.onclick = () => loadMessageAttachments(message, container);
    container.replaceChildren(emptyNode(error.message), retry);
  }
}

async function transferCurrentMessage(message, targetFolder, move, button) {
  if (!targetFolder) return;
  if (move) {
    const confirmed = await confirmAction(
      "移动这封邮件？",
      `将 UID ${message.uid} 从“${message.folder}”移动到“${targetFolder}”。此操作会修改云端邮箱。`,
      "确认移动",
      { destructive: true }
    );
    if (!confirmed) return;
  }
  setBusy(button, true, move ? "移动中…" : "复制中…");
  try {
    await apiPost(`messages/${move ? "move" : "copy"}`, {
      account_id: message.account_id,
      source_folder: message.folder,
      target_folder: targetFolder,
      uid: message.uid,
    });
    showSnackbar(move ? "邮件已移动到目标文件夹" : "邮件已复制到目标文件夹", "success");
    await loadFolders();
    if (move) {
      returnToMessageList();
      await loadMessages(true);
    }
  } catch (error) {
    showSnackbar(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

async function syncCurrent() {
  if (!state.accountId) return;
  setBusy(elements.syncButton, true, "同步中…");
  try {
    const data = await apiPost("sync", { account_id: state.accountId, folder: state.folder });
    const failed = (data.results || []).find((item) => !item.success);
    if (failed) throw new Error(failed.error || "同步失败");
    await loadOverview();
    await loadFolders();
    await loadMessages(true);
    showSnackbar("云端索引同步完成", "success");
  } catch (error) {
    showSnackbar(error.message, "error");
  } finally {
    setBusy(elements.syncButton, false);
  }
}

/* ---------- 视图切换 ---------- */

async function switchTab(tab) {
  state.activeTab = tab;
  setMobileNavigation(false);
  if (tab !== "mailbox") setSelectedMessage(null);
  document.querySelectorAll(".nav-button").forEach((button) => {
    button.classList.toggle("active", button.dataset.tab === tab);
  });
  $("#mailbox-view").classList.toggle("active", tab === "mailbox");
  $("#drafts-view").classList.toggle("active", tab === "drafts");
  $("#accounts-view").classList.toggle("active", tab === "accounts");

  const titles = {
    mailbox: ["收件箱", "从本地索引快速浏览，打开正文时实时校验云端状态。"],
    drafts: ["写信与草稿", "撰写新邮件、回复或转发，审核并发送 Agent 起草的邮件。"],
    accounts: ["账户概览", "查看多邮箱运行状态、索引进度、附件配额，并测试 IMAP / SMTP 连接。"],
  };
  const [title, subtitle] = titles[tab] || titles.mailbox;
  elements.pageTitle.textContent = title;
  elements.pageSubtitle.textContent = subtitle;
  elements.syncButton.classList.toggle("hidden", tab !== "mailbox");

  if (tab === "drafts") await loadDrafts();
  if (tab === "accounts") await loadOverview();
}

/* ---------- 写信与草稿箱 ---------- */

async function loadDrafts() {
  try {
    const params = { limit: 200 };
    if (state.draftFilterStatus) params.status = state.draftFilterStatus;
    const data = await apiGet("drafts", params);
    state.drafts = data.items || [];
    renderDraftList();
    updatePendingDraftsBadge();
  } catch (error) {
    elements.draftList.replaceChildren(emptyNode(error.message));
    showSnackbar(error.message, "error");
  }
}

function updatePendingDraftsBadge() {
  const pendingCount = state.drafts.filter((item) => item.status === "pending_review").length;
  elements.draftsBadge.textContent = String(pendingCount);
  elements.draftsBadge.classList.toggle("hidden", pendingCount === 0);
}

function renderDraftList() {
  elements.draftList.replaceChildren();
  if (!state.drafts.length) {
    elements.draftList.append(emptyNode("暂无草稿。点击“新建”或左侧“写新邮件”开始撰写。"));
    return;
  }
  for (const draft of state.drafts) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `draft-item${draft.draft_id === state.draft?.draft_id ? " active" : ""}`;

    const row = document.createElement("div");
    row.className = "draft-item-row";
    const subject = document.createElement("strong");
    subject.textContent = draft.subject || "(无主题)";
    const status = document.createElement("span");
    status.className = `status-chip ${draft.status}`;
    status.textContent = `${draft.source === "bot" ? "Agent · " : ""}${draftStatusLabel(draft.status)}`;
    row.append(subject, status);

    const to = document.createElement("small");
    to.textContent = `${draft.account_id} → ${(draft.to_addrs || []).join(", ") || "未填写收件人"}${draft.attachment_count ? ` · 📎 ${draft.attachment_count}` : ""}`;

    button.append(row, to);
    button.onclick = () => openDraft(draft.draft_id);
    elements.draftList.append(button);
  }
}

async function canReplaceDraft() {
  if (state.draftBusy) {
    showSnackbar("请等待当前草稿操作完成。", "error");
    return false;
  }
  if (!state.draftDirty) return true;
  return confirmAction(
    "放弃未保存的修改？",
    "当前正文或附件尚未保存，切换将丢弃未保存内容。",
    "放弃修改",
    { destructive: true }
  );
}

async function openDraft(draftId) {
  if (!(await canReplaceDraft())) return;
  if (state.draftBusy) return;
  state.draftBusy = true;
  renderDraftStatus();
  const session = ++state.draftSession;
  try {
    const draft = await apiGet("draft", { draft_id: draftId });
    if (session !== state.draftSession) return;
    selectDraft(draft);
  } catch (error) {
    showSnackbar(error.message, "error");
    await loadDrafts();
  } finally {
    state.draftBusy = false;
    renderDraftStatus();
  }
}

function selectDraft(draft) {
  state.draftSession += 1;
  state.draft = draft;
  state.draftDirty = false;
  state.draftAttachments = [...(draft.attachments || [])];
  state.replyPrefill = null;
  elements.attachmentProgress.textContent =
    "支持点击添加或直接拖拽文件到此区域；添加附件时会自动先保存草稿。";
  elements.draftAccount.value = draft.account_id;
  elements.draftTo.value = (draft.to_addrs || []).join(", ");
  elements.draftCc.value = (draft.cc_addrs || []).join(", ");
  elements.draftBcc.value = (draft.bcc_addrs || []).join(", ");
  elements.draftSubject.value = draft.subject || "";
  elements.draftBody.value = draft.body_text || "";
  elements.draftHeading.textContent = draft.subject || "未命名草稿";
  elements.deleteDraft.classList.remove("hidden");
  renderDraftAttachments();
  renderDraftStatus();
  renderDraftList();
}

async function newDraft(prefill = {}, skipPrompt = false) {
  if (!skipPrompt && !(await canReplaceDraft())) return;
  state.draftSession += 1;
  state.draft = null;
  state.draftDirty = Boolean(prefill.subject || prefill.body || prefill.to);
  state.draftAttachments = [];
  state.replyPrefill = prefill.reply_uid
    ? { reply_uid: prefill.reply_uid, reply_folder: prefill.reply_folder }
    : null;
  elements.attachmentProgress.textContent =
    "支持点击添加或直接拖拽文件到此区域；添加附件时会自动先保存草稿。";
  elements.draftAccount.value =
    prefill.account_id || state.accountId || elements.draftAccount.options[0]?.value || "";
  elements.draftTo.value = prefill.to || "";
  elements.draftCc.value = "";
  elements.draftBcc.value = "";
  elements.draftSubject.value = prefill.subject || "";
  elements.draftBody.value = prefill.body || "";
  elements.draftHeading.textContent = prefill.heading || prefill.subject || "写新邮件";
  elements.deleteDraft.classList.add("hidden");
  renderDraftAttachments();
  renderDraftStatus();
  renderDraftList();
}

function renderDraftStatus() {
  const status = state.draft?.status || "editing";
  const isBot = state.draft?.source === "bot";
  const immutable = ["sending", "sent", "cancelled"].includes(status);

  elements.draftSourceBadge.classList.toggle("hidden", !state.draft);
  if (state.draft) {
    elements.draftSourceBadge.textContent = isBot ? "Agent 起草" : "手动撰写";
    elements.draftSourceBadge.className = `status-chip ${isBot ? "warn" : "neutral"}`;
  }

  elements.draftStatus.textContent = state.draftDirty
    ? "有未保存修改"
    : state.draft
      ? draftStatusLabel(status)
      : "未保存";
  elements.draftStatus.className = `status-chip ${state.draftDirty ? "neutral" : status}`;

  elements.botReviewBanner.classList.toggle("hidden", !(isBot && !immutable && status !== "approved"));
  elements.draftErrorBanner.textContent = state.draft?.last_error || "";
  elements.draftErrorBanner.classList.toggle("hidden", !state.draft?.last_error);

  // Bot 草稿必须显式“审核通过”再发送；手动草稿可直接点“发送邮件”
  elements.approveDraft.classList.toggle("hidden", !isBot);
  elements.approveDraft.disabled =
    state.draftBusy || !state.draft || state.draftDirty || immutable || status === "approved";

  if (isBot) {
    elements.sendDraft.textContent = "确认发送";
    elements.sendDraft.disabled =
      state.draftBusy || !state.draft || state.draftDirty || status !== "approved";
  } else {
    elements.sendDraft.textContent = "发送邮件";
    elements.sendDraft.disabled =
      state.draftBusy || immutable || !elements.draftAccount.value;
  }

  elements.deleteDraft.disabled = state.draftBusy || !state.draft || status === "sending";
  elements.saveDraft.disabled = state.draftBusy || immutable || !elements.draftAccount.value;
  elements.addAttachment.disabled = state.draftBusy || immutable || !elements.draftAccount.value;
  elements.attachmentInput.disabled = state.draftBusy || immutable;
  elements.draftAccount.disabled =
    state.draftBusy || Boolean(state.draft) || state.draftAttachments.length > 0;
  selects.draftAccount?.sync();

  elements.newDraftButton.disabled = state.draftBusy;
  elements.draftAttachments.querySelectorAll("[data-remove-attachment]").forEach((button) => {
    button.disabled = state.draftBusy || immutable;
  });
  for (const input of [
    elements.draftTo,
    elements.draftCc,
    elements.draftBcc,
    elements.draftSubject,
    elements.draftBody,
  ]) {
    input.disabled = state.draftBusy || immutable;
  }
}

function renderDraftAttachments() {
  elements.draftAttachments.replaceChildren();
  const total = state.draftAttachments.reduce((sum, item) => sum + (item.size_bytes || 0), 0);
  elements.draftAttachmentTotal.textContent = state.draftAttachments.length
    ? `${state.draftAttachments.length} 个附件 · 共 ${formatBytes(total)}`
    : "未添加附件";

  for (const item of state.draftAttachments) {
    const row = attachmentRow(item);
    const actions = document.createElement("div");
    actions.className = "attachment-actions";

    const download = document.createElement("button");
    download.type = "button";
    download.className = "button secondary compact";
    download.textContent = "下载";
    download.disabled = Boolean(item.missing);
    download.onclick = () =>
      downloadAttachment(
        "attachments/download",
        { account_id: elements.draftAccount.value, attachment_id: item.attachment_id },
        item.filename,
        download
      );

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "button danger ghost compact";
    remove.textContent = "移除";
    remove.dataset.removeAttachment = item.attachment_id;
    remove.onclick = () => {
      if (state.draftBusy || ["sending", "sent", "cancelled"].includes(state.draft?.status)) return;
      state.draftAttachments = state.draftAttachments.filter(
        (value) => value.attachment_id !== item.attachment_id
      );
      state.draftDirty = true;
      renderDraftAttachments();
      renderDraftStatus();
    };
    actions.append(download, remove);
    row.append(actions);
    elements.draftAttachments.append(row);
  }
  renderDraftStatus();
}

async function uploadFilesToDraft(files) {
  if (!files.length || state.draftBusy || ["sending", "sent", "cancelled"].includes(state.draft?.status)) {
    return;
  }
  if ((!state.draft || state.draftDirty) && !(await saveDraft({ silent: true }))) return;
  const accountId = elements.draftAccount.value;
  const session = state.draftSession;
  state.draftBusy = true;
  renderDraftStatus();
  let completed = 0;
  try {
    if (!state.bridge.upload) throw new Error("当前宿主不支持附件上传，请升级 AstrBot。");
    for (const file of files) {
      elements.attachmentProgress.textContent = `正在上传 ${completed + 1}/${files.length}：${file.name}`;
      const draft = unwrap(
        await state.bridge.upload(
          `attachments/upload/${accountId}/${state.draft.draft_id}/${state.draft.revision}`,
          file
        )
      );
      if (session !== state.draftSession) return;
      state.draft = draft;
      state.draftAttachments = [...(draft.attachments || [])];
      state.draftDirty = false;
      completed += 1;
      renderDraftAttachments();
    }
    elements.attachmentProgress.textContent = `已上传 ${completed} 个附件。`;
    showSnackbar(`成功上传 ${completed} 个附件`, "success");
  } catch (error) {
    if (session === state.draftSession) {
      elements.attachmentProgress.textContent = `${error.message}${completed ? `（已保留 ${completed} 个已上传附件）` : ""}`;
      showSnackbar(error.message, "error");
    }
  } finally {
    await loadDrafts();
    state.draftBusy = false;
    renderDraftStatus();
  }
}

function draftFormPayload() {
  return {
    account_id: elements.draftAccount.value,
    to_addrs: elements.draftTo.value,
    cc_addrs: elements.draftCc.value,
    bcc_addrs: elements.draftBcc.value,
    subject: elements.draftSubject.value,
    body_text: elements.draftBody.value,
    attachment_ids: state.draftAttachments.map((item) => item.attachment_id),
  };
}

async function saveDraft({ silent = false } = {}) {
  if (state.draftBusy) return null;
  state.draftBusy = true;
  renderDraftStatus();
  setBusy(elements.saveDraft, true, "保存中…");
  try {
    let saved;
    if (state.draft) {
      saved = await apiPost("drafts/update", {
        ...draftFormPayload(),
        draft_id: state.draft.draft_id,
        revision: state.draft.revision,
      });
    } else {
      saved = await apiPost("drafts/create", {
        ...draftFormPayload(),
        ...(state.replyPrefill || {}),
      });
    }
    state.draft = saved;
    state.replyPrefill = null;
    state.draftDirty = false;
    await loadDrafts();
    selectDraft(saved);
    if (!silent) showSnackbar("草稿已保存", "success");
    return saved;
  } catch (error) {
    showSnackbar(error.message, "error");
    return null;
  } finally {
    state.draftBusy = false;
    setBusy(elements.saveDraft, false);
    renderDraftStatus();
  }
}

async function approveDraft() {
  if (state.draftBusy || !state.draft || state.draftDirty) return;
  state.draftBusy = true;
  renderDraftStatus();
  setBusy(elements.approveDraft, true, "审核中…");
  try {
    const approved = await apiPost("drafts/approve", {
      draft_id: state.draft.draft_id,
      revision: state.draft.revision,
    });
    state.draft = approved;
    await loadDrafts();
    selectDraft(approved);
    showSnackbar("草稿已审核通过，现在可以点击“确认发送”", "success");
  } catch (error) {
    showSnackbar(error.message, "error");
  } finally {
    state.draftBusy = false;
    setBusy(elements.approveDraft, false);
    renderDraftStatus();
  }
}

async function sendDraft() {
  if (state.draftBusy) return;
  const isBot = state.draft?.source === "bot";

  if (isBot) {
    if (!state.draft || state.draft.status !== "approved" || state.draftDirty) return;
  } else {
    if (!state.draft || state.draftDirty) {
      const saved = await saveDraft({ silent: true });
      if (!saved) return;
    }
  }

  state.draftBusy = true;
  renderDraftStatus();
  const recipient = (state.draft.to_addrs || []).join(", ");
  const attachments = state.draftAttachments;
  const attachmentSummary = attachments.length
    ? `\n附件 ${attachments.length} 个（共 ${formatBytes(attachments.reduce((sum, item) => sum + (item.size_bytes || 0), 0))}）：\n${attachments.map((item) => `• ${item.filename}（${formatBytes(item.size_bytes)}）`).join("\n")}`
    : "\n不含附件。";
  const confirmed = await confirmAction(
    "确认发送这封邮件？",
    `发件账户：${state.draft.account_id}\n收件人：${recipient || "（未填写）"}\n主题：${state.draft.subject || "(无主题)"}${attachmentSummary}\n\n发送后无法撤回。`,
    "确认发送",
    { destructive: true }
  );
  if (!confirmed) {
    state.draftBusy = false;
    renderDraftStatus();
    return;
  }

  setBusy(elements.sendDraft, true, "发送中…");
  try {
    const endpoint = isBot ? "drafts/send" : "drafts/quick_send";
    const sent = await apiPost(endpoint, {
      draft_id: state.draft.draft_id,
      revision: state.draft.revision,
    });
    state.draft = sent;
    await loadDrafts();
    selectDraft(sent);
    showSnackbar("邮件已成功发送", "success");
  } catch (error) {
    showSnackbar(error.message, "error");
    await loadDrafts();
    if (state.draft) {
      try {
        selectDraft(await apiGet("draft", { draft_id: state.draft.draft_id }));
      } catch (_refreshErr) {
        // 忽略二次刷新错误
      }
    }
  } finally {
    state.draftBusy = false;
    setBusy(elements.sendDraft, false);
    renderDraftStatus();
  }
}

async function deleteDraft() {
  if (state.draftBusy || !state.draft) return;
  state.draftBusy = true;
  renderDraftStatus();
  const confirmed = await confirmAction(
    "删除这条草稿？",
    "仅删除本地草稿记录，不会影响云端已发送或收件箱邮件。",
    "确认删除",
    { destructive: true }
  );
  if (!confirmed) {
    state.draftBusy = false;
    renderDraftStatus();
    return;
  }
  try {
    await apiPost("drafts/delete", {
      draft_id: state.draft.draft_id,
      revision: state.draft.revision,
    });
    await newDraft({}, true);
    await loadDrafts();
    showSnackbar("草稿已删除", "success");
  } catch (error) {
    showSnackbar(error.message, "error");
  } finally {
    state.draftBusy = false;
    renderDraftStatus();
  }
}

async function startReply(message) {
  await switchTab("drafts");
  const subject = /^re:/i.test(message.subject || "")
    ? message.subject
    : `Re: ${message.subject || "(无主题)"}`;
  await newDraft({
    heading: `回复：${message.subject || "(无主题)"}`,
    account_id: message.account_id,
    to: message.reply_to || message.from_addr,
    subject,
    reply_uid: message.uid,
    reply_folder: message.folder,
  });
}

async function startForward(message) {
  await switchTab("drafts");
  const subject = /^(fwd|fw):/i.test(message.subject || "")
    ? message.subject
    : `Fwd: ${message.subject || "(无主题)"}`;
  const sender = message.from_name
    ? `${message.from_name} <${message.from_addr}>`
    : message.from_addr || "未知发件人";
  const quoted = [
    "",
    "",
    "---------- 转发的邮件 ----------",
    `发件人：${sender}`,
    `时间：${message.date || "未知"}`,
    `主题：${message.subject || "(无主题)"}`,
    "",
    message.body || "",
  ].join("\n");
  await newDraft({
    heading: `转发：${message.subject || "(无主题)"}`,
    account_id: message.account_id,
    to: "",
    subject,
    body: quoted,
  });
  if (message.has_attachments) {
    showSnackbar("转发正文已填充；如需携带原邮件附件，可在邮件详情中点击“转存到草稿”。");
  }
}

/* ---------- 账户概览视图 ---------- */

function renderAccountsOverview() {
  const cache = state.attachmentCache;
  if (cache) {
    const pct =
      cache.max_total_bytes > 0
        ? Math.min(100, Math.round((cache.total_bytes / cache.max_total_bytes) * 100))
        : 0;
    elements.accountsCacheText.textContent = `已使用 ${formatBytes(cache.total_bytes)} / ${formatBytes(cache.max_total_bytes)}（${cache.attachment_count} 个文件，受保护 ${formatBytes(cache.protected_bytes)}，保留 ${cache.retention_days} 天）`;
    elements.accountsCacheBar.style.width = `${pct}%`;
  } else {
    elements.accountsCacheText.textContent = "本地索引未启用，附件缓存不可用。";
    elements.accountsCacheBar.style.width = "0%";
  }

  const modeLabel = { title: "仅通知标题", llm: "人格转述", cron: "定时 Agent 转述" };
  const notif = modeLabel[state.pluginInfo.notification_mode] || "仅通知标题";
  const llmWrite = state.pluginInfo.llm_write_enabled ? "Agent 写信已开启" : "Agent 写信已关闭";
  elements.accountsModePill.textContent = `${notif} · ${llmWrite}`;

  elements.accountsGrid.replaceChildren();
  if (!state.accounts.length) {
    elements.accountsGrid.append(
      emptyNode("尚未配置任何启用的邮箱账户，请前往 AstrBot 插件配置页添加。")
    );
    return;
  }

  for (const account of state.accounts) {
    const card = document.createElement("article");
    card.className = "card account-card";

    const head = document.createElement("div");
    head.className = "account-card-head";
    const info = document.createElement("div");
    const title = document.createElement("h3");
    const dot = document.createElement("span");
    const ok = account.runtime_status?.ok;
    dot.className = `status-dot${ok === false ? " off" : ok === undefined || ok === null ? " idle" : ""}`;
    title.append(dot, document.createTextNode(account.name));
    const sub = document.createElement("small");
    sub.textContent = `${account.email || "未填邮箱地址"} · ID: ${account.account_id}`;
    info.append(title, sub);

    const statePill = document.createElement("span");
    statePill.className = `status-chip ${ok === true ? "ok" : ok === false ? "error" : "neutral"}`;
    statePill.textContent = ok === true ? "在线正常" : ok === false ? "存在异常" : "待检查";
    head.append(info, statePill);

    const caps = document.createElement("div");
    caps.className = "capability-chips";
    const capList = [
      ["接收通知", account.receive_enabled],
      ["查询邮件", account.query_enabled],
      ["发送回复", account.send_enabled],
      ["文件夹整理", account.organize_enabled],
      [account.proxy_type && account.proxy_type !== "none" ? `代理 ${account.proxy_type.toUpperCase()}` : "直连", account.proxy_type && account.proxy_type !== "none"],
    ];
    for (const [label, on] of capList) {
      const chip = document.createElement("span");
      chip.className = `cap-chip${on ? " on" : ""}`;
      chip.textContent = label;
      caps.append(chip);
    }

    const metrics = document.createElement("div");
    metrics.className = "account-metrics";
    const idx = account.index || {};
    const metricRows = [
      ["有效索引", `${idx.active || 0} 封（主文件夹 ${account.folder}）`],
      ["正文缓存", `${idx.cached_bodies || 0} 封 · ${formatBytes(idx.cached_body_bytes || 0)}`],
      ["历史状态", idx.history_complete ? "历史已完整" : "后台渐进回填中"],
      ["最近状态", account.runtime_status?.detail || "尚未检查"],
    ];
    for (const [k, v] of metricRows) {
      const cell = document.createElement("div");
      const label = document.createElement("span");
      label.textContent = k;
      const val = document.createElement("strong");
      val.textContent = v;
      cell.append(label, val);
      metrics.append(cell);
    }

    const actions = document.createElement("div");
    actions.className = "account-card-actions";

    const openBtn = document.createElement("button");
    openBtn.type = "button";
    openBtn.className = "button primary compact";
    openBtn.textContent = "进入收件箱";
    openBtn.disabled = !account.query_enabled;
    openBtn.onclick = async () => {
      state.accountId = account.account_id;
      state.folder = "";
      renderAccounts();
      await switchTab("mailbox");
      await loadFolders();
      await loadMessages(true);
    };

    const testBtn = document.createElement("button");
    testBtn.type = "button";
    testBtn.className = "button secondary compact";
    testBtn.textContent = "测试连接";
    testBtn.onclick = async () => {
      setBusy(testBtn, true, "测试中…");
      try {
        const res = await apiPost("accounts/test", { account_id: account.account_id });
        const imapText = res.imap?.tested
          ? `IMAP ${res.imap.ok ? "成功" : "失败：" + res.imap.message}`
          : "IMAP 未启用";
        const smtpText = res.smtp?.tested
          ? `SMTP ${res.smtp.ok ? "成功" : "失败：" + res.smtp.message}`
          : "SMTP 未启用";
        const allOk = (!res.imap?.tested || res.imap.ok) && (!res.smtp?.tested || res.smtp.ok);
        showSnackbar(`${account.name}：${imapText}；${smtpText}`, allOk ? "success" : "error");
      } catch (error) {
        showSnackbar(error.message, "error");
      } finally {
        setBusy(testBtn, false);
      }
    };

    const syncBtn = document.createElement("button");
    syncBtn.type = "button";
    syncBtn.className = "button secondary compact";
    syncBtn.textContent = "立即同步";
    syncBtn.disabled = !account.query_enabled;
    syncBtn.onclick = async () => {
      setBusy(syncBtn, true, "同步中…");
      try {
        const data = await apiPost("sync", { account_id: account.account_id });
        const failed = (data.results || []).find((item) => !item.success);
        if (failed) throw new Error(failed.error || "同步失败");
        await loadOverview();
        showSnackbar(`${account.name} 同步完成`, "success");
      } catch (error) {
        showSnackbar(error.message, "error");
      } finally {
        setBusy(syncBtn, false);
      }
    };

    actions.append(openBtn, testBtn, syncBtn);
    card.append(head, caps, metrics, actions);
    elements.accountsGrid.append(card);
  }
}

/* ---------- 新建文件夹 ---------- */

async function createFolderFromUi() {
  if (!currentAccount()?.organize_enabled) {
    showSnackbar("请先在该邮箱账户配置中开启“允许 WebUI 整理邮件和文件夹”。", "error");
    return;
  }
  const modal = $("#input-modal");
  const input = $("#folder-name-input");
  input.value = "";
  const name = await new Promise((resolve) => {
    let cleanup = () => {};
    const finish = (value) => {
      $("#folder-modal-confirm").onclick = null;
      $("#folder-modal-cancel").onclick = null;
      input.onkeydown = null;
      cleanup();
      resolve(value);
    };
    cleanup = prepareModal(modal, () => finish(""), input);
    $("#folder-modal-confirm").onclick = () => finish(input.value.trim());
    $("#folder-modal-cancel").onclick = () => finish("");
    input.onkeydown = (event) => {
      if (event.key === "Enter") finish(input.value.trim());
    };
  });
  if (!name) return;
  try {
    await apiPost("folders/create", { account_id: state.accountId, name });
    await loadFolders();
    showSnackbar(`文件夹“${name}”已创建`, "success");
  } catch (error) {
    showSnackbar(error.message, "error");
  }
}

/* ---------- 事件绑定与启动 ---------- */

function bindEvents() {
  selects.mobileAccount = new CustomSelect(elements.mobileAccount, { placeholder: "选择账户" });
  selects.mobileFolder = new CustomSelect(elements.mobileFolder, { placeholder: "选择文件夹", alignRight: true });
  selects.draftStatusFilter = new CustomSelect(elements.draftStatusFilter, { placeholder: "全部状态" });
  selects.draftAccount = new CustomSelect(elements.draftAccount, { placeholder: "选择发件账户" });

  setMobileNavigation(false);
  document.querySelectorAll(".nav-button").forEach((button) => {
    button.addEventListener("click", () => switchTab(button.dataset.tab));
  });

  elements.composeButton.addEventListener("click", async () => {
    await switchTab("drafts");
    await newDraft({ account_id: state.accountId });
  });

  elements.navToggle.addEventListener("click", () => setMobileNavigation(true));
  elements.navClose.addEventListener("click", () => setMobileNavigation(false));
  elements.navScrim.addEventListener("click", () => setMobileNavigation(false));
  window.addEventListener("resize", () => {
    if (window.innerWidth > 960) setMobileNavigation(false);
  });

  elements.syncButton.addEventListener("click", syncCurrent);

  elements.mobileAccount.addEventListener("change", async () => {
    state.accountId = elements.mobileAccount.value;
    state.folder = "";
    setSelectedMessage(null);
    renderAccounts();
    await loadFolders();
    await loadMessages(true);
  });

  elements.mobileFolder.addEventListener("change", async () => {
    state.folder = elements.mobileFolder.value;
    setSelectedMessage(null);
    renderFolders();
    await loadMessages(true);
  });

  elements.refreshFolders.addEventListener("click", async () => {
    try {
      await loadFolders(true);
      showSnackbar("文件夹清单已刷新", "success");
    } catch (error) {
      showSnackbar(error.message, "error");
    }
  });

  elements.newFolder.addEventListener("click", () => {
    setMobileNavigation(false);
    createFolderFromUi();
  });

  elements.searchButton.addEventListener("click", () => loadMessages(true));
  elements.mailSearch.addEventListener("keydown", (event) => {
    if (event.key === "Enter") loadMessages(true);
  });
  elements.loadMore.addEventListener("click", () => loadMessages(false));

  elements.draftStatusFilter.addEventListener("change", () => {
    state.draftFilterStatus = elements.draftStatusFilter.value;
    void loadDrafts();
  });

  elements.newDraftButton.addEventListener("click", () => newDraft({ account_id: state.accountId }));
  elements.saveDraft.addEventListener("click", () => saveDraft());
  elements.approveDraft.addEventListener("click", approveDraft);
  elements.sendDraft.addEventListener("click", sendDraft);
  elements.deleteDraft.addEventListener("click", deleteDraft);

  elements.addAttachment.addEventListener("click", () => elements.attachmentInput.click());
  elements.attachmentInput.addEventListener("change", () => {
    const files = [...elements.attachmentInput.files];
    elements.attachmentInput.value = "";
    void uploadFilesToDraft(files);
  });

  // 支持拖拽上传附件
  elements.attachmentDropzone.addEventListener("dragover", (event) => {
    event.preventDefault();
    if (!elements.addAttachment.disabled) {
      elements.attachmentDropzone.classList.add("drag-over");
    }
  });
  elements.attachmentDropzone.addEventListener("dragleave", () => {
    elements.attachmentDropzone.classList.remove("drag-over");
  });
  elements.attachmentDropzone.addEventListener("drop", (event) => {
    event.preventDefault();
    elements.attachmentDropzone.classList.remove("drag-over");
    if (elements.addAttachment.disabled) return;
    const files = [...(event.dataTransfer?.files || [])];
    if (files.length) void uploadFilesToDraft(files);
  });

  window.addEventListener("beforeunload", (event) => {
    if (state.draftDirty || state.draftBusy) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  [
    elements.draftAccount,
    elements.draftTo,
    elements.draftCc,
    elements.draftBcc,
    elements.draftSubject,
    elements.draftBody,
  ].forEach((input) => {
    input.addEventListener("input", () => {
      state.draftDirty = true;
      elements.draftHeading.textContent = elements.draftSubject.value || "写新邮件";
      renderDraftStatus();
    });
  });
}

async function start() {
  try {
    state.bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
    if (!state.bridge) throw new Error("AstrBot Plugin View Bridge 不可用");
    const context = await state.bridge.ready();
    applyContext(context || {});
    const off = state.bridge.onContext?.((nextContext) => applyContext(nextContext || {}));
    if (typeof off === "function") {
      window.addEventListener("beforeunload", off);
    }
    bindEvents();
    await loadOverview();
    await loadFolders();
    await loadMessages(true);
    await loadDrafts();
    await newDraft({ account_id: state.accountId }, true);
  } catch (error) {
    elements.runtimeState.textContent = "页面初始化失败";
    elements.runtimeState.className = "status-chip error";
    showSnackbar(error.message, "error");
  }
}

start();
