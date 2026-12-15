// Service worker: shows treasure hunt alerts when the server pushes them, even if the page is closed.
// It has to be served from the site root (/sw.js) so it covers the whole site.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let d = {};
  try { d = event.data ? event.data.json() : {}; } catch (e) { d = { body: event.data ? event.data.text() : "" }; }
  // Every push must show something (iPhone and Chrome both insist), so fall back to generic words.
  const opts = {
    body: d.body || "Tap to see it.",
    tag: d.tag || "clue",
    icon: "/static/icon-192.png?v=2", // the lifesaver flag; on iPhone alerts show the Home Screen icon instead
    badge: "/static/badge-96.png?v=2", // Android status bar: a white flag silhouette (it only uses the shape)
    data: { url: d.url || "/#hunt" },
  };
  if (d.image) opts.image = new URL(d.image, self.location.origin).href; // shown on Android; iPhone ignores it
  event.waitUntil(
    self.registration.showNotification(d.title || "New treasure hunt clue!", opts).then(() =>
      // Tell any open page to fetch the clue now instead of waiting for its next refresh.
      self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((cs) => cs.forEach((c) => c.postMessage({ type: "clue" })))
    )
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = new URL((event.notification.data && event.notification.data.url) || "/#hunt", self.location.origin).href;
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((cs) => {
      const open = cs.find((c) => new URL(c.url).origin === self.location.origin);
      if (open) { open.postMessage({ type: "clue", focus: true }); return open.focus(); }
      return self.clients.openWindow(url);
    })
  );
});
