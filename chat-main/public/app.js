"use strict";

const MAX_COMPLETED_MESSAGES = 12;
const STREAM_IDLE_TIMEOUT_MS = 70000;
const DINGTALK_CORP_ID = document.querySelector('meta[name="dingtalk-corp-id"]')?.content?.trim() || "";
const DINGTALK_SDK_URL =
  "https://g.alicdn.com/dingding/dingtalk-jsapi/2.13.4/dingtalk.open.js";
const DINGTALK_SDK_TIMEOUT_MS = 10000;
const DINGTALK_AUTH_TIMEOUT_MS = 15000;

const authGate = document.querySelector("#authGate");
const authStatusTitle = document.querySelector("#authStatusTitle");
const authStatusMessage = document.querySelector("#authStatusMessage");
const authRetryButton = document.querySelector("#authRetryButton");
const chatApp = document.querySelector("#chatApp");
const messageList = document.querySelector("#messageList");
const chatForm = document.querySelector("#chatForm");
const messageInput = document.querySelector("#messageInput");
const sendButton = document.querySelector("#sendButton");
const formStatus = document.querySelector("#formStatus");
const serviceStatus = document.querySelector("#serviceStatus");
const serviceStatusText = document.querySelector("#serviceStatusText");

const conversation = [];
let isSubmitting = false;
let serviceState = "checking";
let pendingScrollFrame = null;
let entryState = "idle";

function loadDingTalkSdk() {
  if (window.dd) {
    return Promise.resolve(window.dd);
  }

  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = DINGTALK_SDK_URL;
    script.async = true;
    let settled = false;
    const timeoutId = window.setTimeout(() => {
      finish(new Error("钉钉 SDK 加载超时，请检查网络后重试。"));
    }, DINGTALK_SDK_TIMEOUT_MS);

    function finish(error) {
      if (settled) {
        return;
      }
      settled = true;
      window.clearTimeout(timeoutId);
      script.onload = null;
      script.onerror = null;
      if (error) {
        script.remove();
        reject(error);
      } else {
        resolve(window.dd);
      }
    }

    script.onload = () => {
      finish(window.dd ? null : new Error("钉钉 SDK 加载异常，请重试。"));
    };
    script.onerror = () => finish(new Error("钉钉 SDK 加载失败，请检查网络后重试。"));
    document.head.append(script);
  });
}

function dingTalkErrorMessage(error, fallback) {
  const message = typeof error === "string"
    ? error
    : error?.errorMessage || error?.errMsg || error?.errmsg || error?.message;
  if (typeof message === "string" && message.trim()) {
    return message.trim().slice(0, 500);
  }
  const code = error?.errorCode ?? error?.errcode ?? error?.error ?? error?.code;
  if (typeof code === "number" || (typeof code === "string" && code.trim())) {
    return `${fallback}（错误码：${String(code).slice(0, 80)}）`;
  }
  return fallback;
}

function requestDingTalkAuthCode(dd) {
  if (!DINGTALK_CORP_ID) {
    return Promise.reject(new Error("请先配置钉钉企业标识。"));
  }
  if (!dd.env?.platform || dd.env.platform === "notInDingTalk") {
    return Promise.reject(new Error("请在钉钉客户端内打开此页面。"));
  }
  if (typeof dd.ready !== "function" || typeof dd.error !== "function"
    || typeof dd.runtime?.permission?.requestAuthCode !== "function") {
    return Promise.reject(new Error("当前钉钉客户端不支持免登验证，请更新客户端后重试。"));
  }

  return new Promise((resolve, reject) => {
    let settled = false;
    let requested = false;
    const timeoutId = window.setTimeout(() => {
      finish(new Error(requested ? "钉钉授权超时，请重试。" : "钉钉初始化超时，请重试。"));
    }, DINGTALK_AUTH_TIMEOUT_MS);

    // Native callbacks can arrive after a timeout or a newer verification attempt.
    function finish(error) {
      if (settled) {
        return;
      }
      settled = true;
      window.clearTimeout(timeoutId);
      if (error) {
        reject(error);
      } else {
        resolve();
      }
    }

    try {
      dd.error((error) => {
        finish(new Error(dingTalkErrorMessage(error, "钉钉初始化失败，请重试。")));
      });
      dd.ready(() => {
        if (settled || requested) {
          return;
        }
        requested = true;
        authStatusMessage.textContent = "正在获取临时授权码...";
        try {
          dd.runtime.permission.requestAuthCode({
            corpId: DINGTALK_CORP_ID,
            onSuccess: (result) => {
              const code = typeof result?.code === "string" ? result.code.trim() : "";
              finish(code ? null : new Error("钉钉未返回有效授权码，请重试。"));
            },
            onFail: (error) => {
              finish(new Error(dingTalkErrorMessage(error, "钉钉授权失败，无法进入系统。")));
            },
          });
        } catch (error) {
          finish(new Error(dingTalkErrorMessage(error, "无法发起钉钉授权，请重试。")));
        }
      });
    } catch (error) {
      finish(new Error(dingTalkErrorMessage(error, "钉钉初始化失败，请重试。")));
    }
  });
}

async function verifyDingTalkAccess() {
  if (entryState === "checking" || entryState === "verified") {
    return;
  }
  entryState = "checking";
  authGate.classList.remove("is-error");
  authGate.setAttribute("aria-busy", "true");
  authStatusTitle.textContent = "正在验证钉钉身份";
  authStatusMessage.textContent = "正在连接钉钉...";
  authRetryButton.disabled = true;

  try {
    const dd = await loadDingTalkSdk();
    authStatusMessage.textContent = "正在初始化钉钉...";
    await requestDingTalkAuthCode(dd);
  } catch (error) {
    entryState = "failed";
    authGate.classList.add("is-error");
    authStatusTitle.textContent = "暂时无法进入";
    authStatusMessage.textContent = dingTalkErrorMessage(error, "钉钉验证失败，请重试。");
    authRetryButton.hidden = false;
    authRetryButton.disabled = false;
    return;
  } finally {
    authGate.setAttribute("aria-busy", "false");
  }

  entryState = "verified";
  authGate.hidden = true;
  chatApp.hidden = false;
  chatApp.removeAttribute("inert");
  messageInput.disabled = false;
  appendMessage(
    "assistant",
    "你好，我是企业知识库助手。你可以向我咨询公司制度、业务流程或相关资料。",
    { instant: true },
  );
  resizeInput();
  updateSendState();
  checkService();
}

function scrollToLatest(behavior = "smooth") {
  if (pendingScrollFrame !== null) {
    cancelAnimationFrame(pendingScrollFrame);
  }
  pendingScrollFrame = requestAnimationFrame(() => {
    messageList.scrollTo({ top: messageList.scrollHeight, behavior });
    pendingScrollFrame = null;
  });
}

function createAvatar() {
  const avatar = document.createElement("div");
  avatar.className = "avatar";
  avatar.textContent = "AI";
  avatar.setAttribute("aria-hidden", "true");
  return avatar;
}

function isSafeHttpUrl(value) {
  if (typeof value !== "string" || !value.trim()) {
    return false;
  }

  try {
    const url = new URL(value, window.location.origin);
    return url.protocol === "http:" || url.protocol === "https:";
  } catch {
    return false;
  }
}

function renderMarkdown(container, text) {
  if (!window.marked?.parse || !window.DOMPurify?.sanitize) {
    container.textContent = text;
    return;
  }

  const parsedHtml = window.marked.parse(text, {
    async: false,
    breaks: true,
    gfm: true,
  });
  const safeHtml = window.DOMPurify.sanitize(parsedHtml, {
    ALLOWED_TAGS: [
      "a", "blockquote", "br", "code", "del", "em", "h1", "h2", "h3",
      "h4", "hr", "li", "ol", "p", "pre", "strong", "sub", "sup",
      "table", "tbody", "td", "th", "thead", "tr", "ul",
    ],
    ALLOWED_ATTR: ["href", "title"],
    ALLOW_ARIA_ATTR: false,
    ALLOW_DATA_ATTR: false,
  });

  container.innerHTML = safeHtml;
  container.querySelectorAll("a").forEach((link) => {
    if (!isSafeHttpUrl(link.getAttribute("href"))) {
      link.replaceWith(document.createTextNode(link.textContent || ""));
      return;
    }
    link.target = "_blank";
    link.rel = "noopener noreferrer";
  });
}

function appendSources(bubble, sources) {
  if (!Array.isArray(sources)) {
    return;
  }

  const validSources = sources
    .filter((source) => source && typeof source.title === "string" && source.title.trim())
    .slice(0, 5);
  if (validSources.length === 0) {
    return;
  }

  const sourceList = document.createElement("div");
  sourceList.className = "source-list";

  const label = document.createElement("span");
  label.textContent = "参考来源：";
  sourceList.append(label);

  validSources.forEach((source, index) => {
    if (index > 0) {
      sourceList.append(document.createTextNode("、"));
    }

    if (source.url && isSafeHttpUrl(source.url)) {
      const link = document.createElement("a");
      link.href = source.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = source.title;
      sourceList.append(link);
    } else {
      const sourceName = document.createElement("span");
      sourceName.textContent = source.title;
      sourceList.append(sourceName);
    }
  });

  bubble.append(sourceList);
}

function appendMessage(role, text, options = {}) {
  const row = document.createElement("article");
  row.className = `message-row ${role}`;

  if (role === "assistant") {
    row.append(createAvatar());
  }

  const bubble = document.createElement("div");
  bubble.className = "message-bubble";
  if (options.error) {
    bubble.classList.add("is-error");
  }

  const content = document.createElement("div");
  content.className = "message-content";
  if (role === "assistant" && !options.error) {
    renderMarkdown(content, text);
  } else {
    content.textContent = text;
  }
  bubble.append(content);

  appendSources(bubble, options.sources);

  row.append(bubble);
  messageList.append(row);
  scrollToLatest(options.instant ? "auto" : "smooth");
  return row;
}

function appendTypingIndicator() {
  const row = document.createElement("article");
  row.className = "message-row assistant";
  row.setAttribute("aria-label", "正在生成回答");
  row.append(createAvatar());

  const bubble = document.createElement("div");
  bubble.className = "message-bubble typing-bubble";
  for (let index = 0; index < 3; index += 1) {
    const dot = document.createElement("span");
    dot.className = "typing-dot";
    dot.setAttribute("aria-hidden", "true");
    bubble.append(dot);
  }

  row.append(bubble);
  messageList.append(row);
  scrollToLatest();
  return row;
}

function appendStreamingMessage() {
  const row = appendMessage("assistant", "");
  const bubble = row.querySelector(".message-bubble");
  const content = bubble.querySelector(".message-content");
  bubble.classList.add("is-streaming");
  row.setAttribute("aria-label", "正在生成回答");
  return { row, bubble, content };
}

function resizeInput() {
  messageInput.style.height = "auto";
  messageInput.style.height = `${Math.min(messageInput.scrollHeight, 120)}px`;
}

function updateSendState() {
  const hasText = messageInput.value.trim().length > 0;
  sendButton.disabled = entryState !== "verified"
    || isSubmitting || serviceState !== "ready" || !hasText;
}

function setSubmitting(value) {
  isSubmitting = value;
  messageInput.readOnly = value;
  updateSendState();
}

function trimConversation() {
  while (conversation.length > MAX_COMPLETED_MESSAGES) {
    conversation.splice(0, 2);
  }
}

async function readError(response) {
  try {
    const data = await response.json();
    if (typeof data.detail === "string") {
      return data.detail;
    }
  } catch {
    // The fallback below is intentionally generic.
  }
  return "请求失败，请稍后重试。";
}

async function consumeEventStream(response, onEvent, onActivity) {
  if (!response.body) {
    throw new Error("当前浏览器无法读取流式回答。");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let eventName = "message";
  let dataLines = [];

  function dispatchEvent() {
    if (dataLines.length === 0) {
      eventName = "message";
      return;
    }

    const currentEvent = eventName;
    const rawData = dataLines.join("\n");
    eventName = "message";
    dataLines = [];

    try {
      onEvent(currentEvent, JSON.parse(rawData));
    } catch (error) {
      if (error instanceof SyntaxError) {
        throw new Error("问答服务返回了无效的流数据。");
      }
      throw error;
    }
  }

  function processLine(rawLine) {
    const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
    if (line === "") {
      dispatchEvent();
    } else if (line.startsWith("event:")) {
      eventName = line.slice(6).trim() || "message";
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).trimStart());
    }
  }

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) {
        break;
      }

      onActivity();
      buffer += decoder.decode(value, { stream: true });
      let lineEnd = buffer.indexOf("\n");
      while (lineEnd !== -1) {
        processLine(buffer.slice(0, lineEnd));
        buffer = buffer.slice(lineEnd + 1);
        lineEnd = buffer.indexOf("\n");
      }
    }

    buffer += decoder.decode();
    if (buffer) {
      processLine(buffer);
    }
    dispatchEvent();
  } finally {
    reader.releaseLock();
  }
}

async function submitQuestion(question) {
  if (entryState !== "verified" || isSubmitting || serviceState !== "ready") {
    return;
  }
  const userMessage = { role: "user", content: question };
  conversation.push(userMessage);
  appendMessage("user", question);

  const typingRow = appendTypingIndicator();
  const controller = new AbortController();
  let timeoutId = null;
  let streamingMessage = null;
  let answerText = "";
  let sources = [];
  let streamFinished = false;

  function armInactivityTimeout() {
    window.clearTimeout(timeoutId);
    timeoutId = window.setTimeout(() => controller.abort(), STREAM_IDLE_TIMEOUT_MS);
  }

  setSubmitting(true);
  formStatus.textContent = "正在生成回答";
  armInactivityTimeout();

  try {
    const response = await fetch("/api/chat/stream", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
      },
      body: JSON.stringify({ messages: conversation }),
      signal: controller.signal,
    });

    if (!response.ok) {
      throw new Error(await readError(response));
    }
    if (!response.headers.get("content-type")?.includes("text/event-stream")) {
      throw new Error("问答服务没有返回流式内容。");
    }

    await consumeEventStream(
      response,
      (eventName, data) => {
        if (eventName === "delta" && typeof data.delta === "string") {
          if (!streamingMessage) {
            typingRow.remove();
            streamingMessage = appendStreamingMessage();
          }
          answerText += data.delta;
          streamingMessage.content.textContent = answerText;
          scrollToLatest("auto");
        } else if (eventName === "sources" && Array.isArray(data.sources)) {
          sources = data.sources;
        } else if (eventName === "done") {
          streamFinished = true;
        } else if (eventName === "error") {
          const detail = typeof data.detail === "string"
            ? data.detail
            : "生成回答时发生错误。";
          throw new Error(detail);
        }
      },
      armInactivityTimeout,
    );

    const finalAnswer = answerText.trim();
    if (!streamFinished || !finalAnswer) {
      throw new Error("问答服务没有完整返回回答。请稍后重试。");
    }

    const assistantMessage = { role: "assistant", content: finalAnswer };
    conversation.push(assistantMessage);
    trimConversation();
    typingRow.remove();
    renderMarkdown(streamingMessage.content, finalAnswer);
    streamingMessage.bubble.classList.remove("is-streaming");
    streamingMessage.row.removeAttribute("aria-label");
    appendSources(streamingMessage.bubble, sources);
    scrollToLatest();
    formStatus.textContent = "回答已生成";
  } catch (error) {
    controller.abort();
    typingRow.remove();
    if (conversation.at(-1) === userMessage) {
      conversation.pop();
    }

    if (streamingMessage) {
      streamingMessage.bubble.classList.remove("is-streaming");
      streamingMessage.row.removeAttribute("aria-label");
      if (!answerText.trim()) {
        streamingMessage.row.remove();
      } else {
        renderMarkdown(streamingMessage.content, answerText);
      }
    }

    const message = error && error.name === "AbortError"
      ? "回答超时，请稍后重试。"
      : error.message || "请求失败，请稍后重试。";
    appendMessage("assistant", message, { error: true });
    formStatus.textContent = message;
  } finally {
    window.clearTimeout(timeoutId);
    setSubmitting(false);
    messageInput.focus();
  }
}

async function checkService() {
  if (entryState !== "verified") {
    return;
  }
  try {
    const response = await fetch("/api/health", {
      headers: { "Accept": "application/json" },
      cache: "no-store",
    });
    if (!response.ok) {
      throw new Error("health check failed");
    }

    const data = await response.json();
    if (data.status === "ok") {
      serviceState = "ready";
      serviceStatus.className = "service-status";
      serviceStatusText.textContent = "智能助手在线";
    } else {
      serviceState = "unavailable";
      serviceStatus.className = "service-status is-unavailable";
      serviceStatusText.textContent = "服务待配置";
    }
  } catch {
    serviceState = "unavailable";
    serviceStatus.className = "service-status is-unavailable";
    serviceStatusText.textContent = "服务暂不可用";
  }
  updateSendState();
}

chatForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const question = messageInput.value.trim();
  if (!question || entryState !== "verified" || isSubmitting || serviceState !== "ready") {
    return;
  }

  messageInput.value = "";
  resizeInput();
  updateSendState();
  submitQuestion(question);
});

messageInput.addEventListener("input", () => {
  resizeInput();
  updateSendState();
});

messageInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    chatForm.requestSubmit();
  }
});

authRetryButton.addEventListener("click", verifyDingTalkAccess);
updateSendState();
verifyDingTalkAccess();
