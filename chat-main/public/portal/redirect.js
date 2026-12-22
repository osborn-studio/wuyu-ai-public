(() => {
  "use strict";

  const { location, navigator } = window;
  if (location.pathname !== "/") {
    return;
  }

  const userAgent = navigator.userAgent || "";
  const isMobile = navigator.userAgentData?.mobile === true
    || /Android|iPhone|iPad|iPod|IEMobile|Windows Phone|webOS|BlackBerry|BB10|Kindle|Silk\/|PlayBook|Tablet/i.test(userAgent)
    // iPadOS can identify itself as desktop Safari.
    || (/Macintosh/i.test(userAgent) && navigator.maxTouchPoints > 1);

  if (isMobile) {
    const destination = new URL("/mobile.html", location.href);
    destination.search = location.search;
    destination.hash = location.hash;
    location.replace(destination.href);
  }
})();
