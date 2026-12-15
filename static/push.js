// Treasure hunt alerts on the guest's phone (web push). Works with /sw.js and the server's /api/push/* routes.
//
// state(key) resolves to one of:
//   "unavailable"  the server has no push key (pywebpush not installed): don't offer alerts
//   "ios-install"  iPhone/iPad in a Safari tab: alerts only work from an installed Home Screen app
//   "unsupported"  this browser can't do push (old browser, or an in-app browser inside Facebook etc.)
//   "denied"       the guest blocked notifications; only they can undo it, in browser settings
//   "ask"          not on yet: show the "Turn on alerts" button
//   "on"           subscribed, and the server knows about it
var Alerts = (function () {
  var ua = navigator.userAgent || "";
  var isIOS = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  var standalone = navigator.standalone === true || (window.matchMedia && matchMedia("(display-mode: standalone)").matches);
  var supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

  function keyBytes(b64) {
    var pad = "=".repeat((4 - b64.length % 4) % 4);
    var raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  function sameKey(sub, bytes) {
    var have = sub.options && sub.options.applicationServerKey;
    if (!have) return true; // can't tell; keep it
    var a = new Uint8Array(have);
    if (a.length !== bytes.length) return false;
    for (var i = 0; i < a.length; i++) if (a[i] !== bytes[i]) return false;
    return true;
  }

  function registration() {
    return navigator.serviceWorker.register("/sw.js").then(function () { return navigator.serviceWorker.ready; });
  }

  // Subscribe this phone (or re-use its subscription) and tell the server. Idempotent, so it is
  // also how we quietly repair things when the phone has permission but the server lost track.
  function subscribe(key) {
    var bytes = keyBytes(key);
    return registration().then(function (reg) {
      return reg.pushManager.getSubscription().then(function (sub) {
        if (sub && !sameKey(sub, bytes)) return sub.unsubscribe().then(function () { return null; }); // server key changed
        return sub;
      }).then(function (sub) {
        return sub || reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes });
      });
    }).then(function (sub) {
      return Vote.api("/api/push/subscribe", { body: { subscription: sub.toJSON() } });
    });
  }

  function state(key) {
    if (!key) return Promise.resolve("unavailable");
    if (!supported) return Promise.resolve(isIOS && !standalone ? "ios-install" : "unsupported");
    if (Notification.permission === "denied") return Promise.resolve("denied");
    if (Notification.permission !== "granted") return Promise.resolve("ask");
    return registration().then(function (reg) { return reg.pushManager.getSubscription(); })
      .then(function (sub) { return sub ? "on" : "ask"; })
      .catch(function () { return "ask"; });
  }

  // Must be called straight from a tap: iPhone refuses to show the permission prompt otherwise.
  function enable(key) {
    return Notification.requestPermission().then(function (perm) {
      if (perm !== "granted") return state(key);
      return subscribe(key).then(function () { return "on"; });
    });
  }

  // On page load: if they already allowed notifications, make sure the server has this phone.
  function sync(key) {
    if (!key || !supported || Notification.permission !== "granted") return Promise.resolve();
    return subscribe(key).catch(function () {});
  }

  function disable() {
    return registration().then(function (reg) { return reg.pushManager.getSubscription(); }).then(function (sub) {
      if (!sub) return;
      var endpoint = sub.endpoint;
      return sub.unsubscribe().then(function () { return Vote.api("/api/push/unsubscribe", { body: { endpoint: endpoint } }); });
    });
  }

  return { state: state, enable: enable, sync: sync, disable: disable, isIOS: isIOS };
})();
