// Shared helpers for the voting pages. All values from the server are set as text, never as HTML.
var Vote = (function () {
  function el(tag, props, kids) {
    var n = document.createElement(tag);
    if (props) for (var k in props) {
      var v = props[k];
      if (v == null || v === false) continue;
      if (k === "text") n.textContent = v;
      else if (k === "cls") n.className = v;
      else if (k.slice(0, 2) === "on") n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : v);
    }
    (kids || []).forEach(function (c) { if (c != null) n.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return n;
  }

  function store(key, val) {
    try {
      if (val === undefined) return localStorage.getItem(key);
      if (val === null) localStorage.removeItem(key); else localStorage.setItem(key, val);
    } catch (e) { return null; }
  }

  function cookie(name, val) {
    if (val === undefined) {
      var m = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
      return m ? decodeURIComponent(m[1]) : null;
    }
    document.cookie = name + "=" + encodeURIComponent(val) + "; max-age=2592000; path=/; samesite=lax";
  }

  function voterId() {
    var id = store("coxvote.voter") || cookie("coxvote_voter");
    if (!id || !/^[A-Za-z0-9-]{16,64}$/.test(id)) {
      id = (self.crypto && crypto.randomUUID) ? crypto.randomUUID()
        : "v" + Date.now().toString(36) + Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2);
    }
    store("coxvote.voter", id);
    cookie("coxvote_voter", id);
    return id;
  }

  function pin(v) { return v === undefined ? (store("coxvote.pin") || "") : store("coxvote.pin", v); }

  function api(path, opts) {
    opts = opts || {};
    var headers = { "Accept": "application/json" };
    if (opts.body !== undefined) headers["Content-Type"] = "application/json";
    if (opts.voter) headers["X-Voter"] = opts.voter;
    if (opts.admin) headers["X-Admin-Pin"] = pin();
    return fetch(path, {
      method: opts.body !== undefined ? "POST" : "GET",
      headers: headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      cache: "no-store"
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) { var e = new Error(data.error || ("Error " + r.status)); e.status = r.status; throw e; }
        return data;
      });
    });
  }

  var toastTimer;
  function toast(msg) {
    var t = document.getElementById("toast");
    if (!t) { t = el("div", { id: "toast", cls: "toast", role: "status", "aria-live": "polite" }); document.body.appendChild(t); }
    t.textContent = msg;
    t.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.classList.remove("show"); }, 2600);
  }

  // Resize a phone photo for upload: a sharp full-size JPEG (longest side 1600px) for the
  // big viewer, and a small one (480px) for the voting grid. Large photos are halved in
  // steps with high-quality smoothing, which avoids the jagged look of a single big shrink.
  function resizeTo(src, w, h, max) {
    var s = Math.min(1, max / Math.max(w, h));
    var tw = Math.max(1, Math.round(w * s)), th = Math.max(1, Math.round(h * s));
    var cur = src, cw = w, ch = h;
    while (cw / 2 >= tw && ch / 2 >= th) {
      var half = document.createElement("canvas");
      half.width = Math.round(cw / 2); half.height = Math.round(ch / 2);
      var hc = half.getContext("2d"); hc.imageSmoothingEnabled = true; hc.imageSmoothingQuality = "high";
      hc.drawImage(cur, 0, 0, half.width, half.height);
      cur = half; cw = half.width; ch = half.height;
    }
    var out = document.createElement("canvas");
    out.width = tw; out.height = th;
    var oc = out.getContext("2d"); oc.imageSmoothingEnabled = true; oc.imageSmoothingQuality = "high";
    oc.drawImage(cur, 0, 0, tw, th);
    return out;
  }

  function jpeg(canvas, maxBytes) {
    var q = 0.88, data;
    do { data = canvas.toDataURL("image/jpeg", q); q -= 0.08; }
    while (data.length * 0.75 > maxBytes && q > 0.4);
    return data;
  }

  function shrinkPhoto(file) {
    return new Promise(function (resolve, reject) {
      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () {
        URL.revokeObjectURL(url);
        var w = img.naturalWidth, h = img.naturalHeight;
        var big = jpeg(resizeTo(img, w, h, 1600), 1400000);
        var small = jpeg(resizeTo(img, w, h, 480), 300000);
        resolve({ preview: small, b64: big.split(",")[1], thumb: small.split(",")[1] });
      };
      img.onerror = function () { URL.revokeObjectURL(url); reject(new Error("That photo couldn't be opened.")); };
      img.src = url;
    });
  }

  function thumb(e, cls) {
    if (e && e.photo) return el("img", { src: e.thumb || e.photo, alt: "", cls: cls || null, loading: "lazy" });
    return el("div", { cls: "tn" + (cls ? " " + cls : ""), text: e ? String(e.num) : "?" });
  }

  // Run fn now and every ms while the page is visible.
  function poll(fn, ms) {
    var t = null;
    function tick() { if (!document.hidden) fn(); }
    function start() { stop(); t = setInterval(tick, ms); }
    function stop() { if (t) clearInterval(t); t = null; }
    document.addEventListener("visibilitychange", function () { if (!document.hidden) { fn(); start(); } else stop(); });
    fn(); start();
    return { now: fn };
  }

  return { el: el, api: api, toast: toast, voterId: voterId, pin: pin, shrinkPhoto: shrinkPhoto, thumb: thumb, poll: poll };
})();
