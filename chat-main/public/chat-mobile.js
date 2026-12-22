(() => {
  "use strict";

  const { navigator, visualViewport } = window;
  const userAgent = navigator.userAgent || "";
  const isMobile = navigator.userAgentData?.mobile === true
    || /Android|iPhone|iPad|iPod|IEMobile|Windows Phone|webOS|BlackBerry|BB10|Kindle|Silk\/|PlayBook|Tablet/i.test(userAgent)
    // iPadOS can identify itself as desktop Safari.
    || (/Macintosh/i.test(userAgent) && navigator.maxTouchPoints > 1);
  const chatApp = document.querySelector("#chatApp");
  if (!isMobile || !chatApp) {
    return;
  }

  const root = document.documentElement;
  const messageList = document.querySelector("#messageList");
  let pendingFrame = null;

  function syncViewport() {
    // Keep pinch zoom available without reflowing the chat into the zoomed area.
    if (visualViewport && visualViewport.scale !== 1) {
      return;
    }
    const height = visualViewport?.height || window.innerHeight || root.clientHeight;
    if (!Number.isFinite(height) || height <= 0) {
      return;
    }
    const top = Math.max(0, visualViewport?.offsetTop || 0);
    const keepLatestVisible = messageList.scrollHeight
      - messageList.clientHeight - messageList.scrollTop <= 24;

    root.style.setProperty("--chat-viewport-height", `${height}px`);
    root.style.setProperty("--chat-viewport-top", `${top}px`);
    if (!chatApp.hidden && keepLatestVisible) {
      messageList.scrollTop = messageList.scrollHeight;
    }
  }

  function scheduleViewportSync() {
    if (pendingFrame !== null) {
      return;
    }
    pendingFrame = window.requestAnimationFrame(() => {
      pendingFrame = null;
      syncViewport();
    });
  }

  root.classList.add("is-mobile-chat");
  syncViewport();
  window.addEventListener("resize", scheduleViewportSync);
  window.addEventListener("orientationchange", scheduleViewportSync);
  window.addEventListener("pageshow", scheduleViewportSync);
  visualViewport?.addEventListener("resize", scheduleViewportSync);
  visualViewport?.addEventListener("scroll", scheduleViewportSync);
})();
