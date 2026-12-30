#!/usr/bin/env python3
"""
MP5 Live — Local CBF Livestreaming Web Platform (Twitch/YouTube-style)
Run on http://127.0.0.1:8787
Zero extra installs (uses Flask, already installed).
"""

import os
import time
from collections import deque
from flask import Flask, Response, jsonify, request

app = Flask(__name__)

# Live ring buffer of timestamped CBF WebP frames (last ~8 seconds)
MAX_BUFFER_FRAMES = 240
stream_state = {
    "live": False,
    "title": "Untitled MP5 Stream",
    "streamer": "CrafterOnMC",
    "width": 960,
    "height": 540,
    "frames": deque(maxlen=MAX_BUFFER_FRAMES),  # (seq, ts_ms, hint, bytes)
    "seq": 0,
    "chat": deque(maxlen=80),
    "viewers": {},  # id -> last_seen
}


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>MP5 Live — CBF Livestreaming Platform</title>
<style>
  :root {
    --bg: #0a0b10; --panel: #131621; --panel-2: #1c2132; --border: #2a3147;
    --text: #eef2ff; --muted: #8f9bb8; --accent: #a855f7; --cyan: #38bdf8;
    --live: #ef4444; --ok: #34d399;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, Segoe UI, sans-serif; background: var(--bg); color: var(--text); }
  nav {
    display: flex; align-items: center; justify-content: space-between;
    padding: 12px 20px; background: var(--panel); border-bottom: 1px solid var(--border);
  }
  .brand { font-weight: 900; font-size: 1.25rem; letter-spacing: 0.04em;
    background: linear-gradient(90deg, var(--cyan), var(--accent));
    -webkit-background-clip: text; background-clip: text; color: transparent; }
  .pill { font-size: 0.72rem; padding: 3px 9px; border-radius: 999px; font-weight: 700; background: var(--panel-2); border: 1px solid var(--border); color: var(--muted); }
  .pill.live { background: rgba(239,68,68,0.2); border-color: var(--live); color: #fecaca; }
  main { display: grid; grid-template-columns: 1fr 310px; gap: 14px; padding: 14px 20px; max-width: 1400px; margin: 0 auto; }
  @media (max-width: 900px) { main { grid-template-columns: 1fr; } }
  .stage { background: #050609; border: 1px solid var(--border); border-radius: 12px; overflow: hidden; }
  canvas { display: block; width: 100%; height: auto; aspect-ratio: 16/9; background: #050609; }
  .bar {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    padding: 12px 14px; background: var(--panel); border: 1px solid var(--border); border-radius: 12px; margin-top: 10px;
  }
  button {
    background: var(--panel-2); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 7px 12px; font-weight: 600; font-size: 0.82rem; cursor: pointer;
  }
  button:hover { border-color: var(--cyan); }
  button.primary { background: linear-gradient(90deg, #9333ea, #0284c7); border: none; color: #fff; }
  button.danger { background: rgba(239,68,68,0.2); border-color: var(--live); color: #fecaca; }
  button.active { border-color: var(--cyan); background: rgba(56,189,248,0.18); }
  input[type="text"] {
    background: #0d1018; border: 1px solid var(--border); color: var(--text);
    padding: 7px 10px; border-radius: 8px; font-size: 0.84rem;
  }
  .chat-card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    display: flex; flex-direction: column; height: calc(100vh - 96px); min-height: 460px;
  }
  .chat-head { padding: 11px 14px; border-bottom: 1px solid var(--border); font-weight: 700; font-size: 0.9rem; display: flex; justify-content: space-between; }
  .chat-log { flex: 1; overflow-y: auto; padding: 10px 12px; font-size: 0.84rem; line-height: 1.45; }
  .chat-msg { margin-bottom: 6px; word-break: break-word; }
  .chat-msg b { color: var(--cyan); }
  .chat-in { display: flex; gap: 6px; padding: 10px; border-top: 1px solid var(--border); }
  .chat-in input { flex: 1; }
  .meta { font-size: 0.78rem; color: var(--muted); }
</style>
</head>
<body>
<nav>
  <div style="display:flex;align-items:center;gap:10px">
    <span class="brand">MP5 LIVE</span>
    <span id="livePill" class="pill">OFFLINE</span>
    <span id="viewerPill" class="pill">0 watching</span>
  </div>
  <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
    <input id="titleIn" type="text" value="Nullwave & GD — CBF Live" style="width:200px">
    <button id="goLiveBtn" class="primary">Go Live</button>
    <button id="stopLiveBtn" class="danger" style="display:none">End Stream</button>
  </div>
</nav>

<main>
  <div>
    <div class="stage"><canvas id="view" width="960" height="540"></canvas></div>
    <div class="bar">
      <div>
        <div id="stTitle" style="font-weight:700;font-size:1rem">Waiting for stream...</div>
        <div id="stMeta" class="meta">CBF Delta-Time Playback &bull; 0 Hz &bull; 0 frames buffered</div>
      </div>
      <div style="display:flex;gap:8px;align-items:center">
        <button id="cbfBtn" class="active">CBF: ON</button>
        <button id="dlReplayBtn">Save Replay (.mp5)</button>
      </div>
    </div>
  </div>

  <aside class="chat-card">
    <div class="chat-head"><span>Stream Chat</span><span class="meta">Live</span></div>
    <div id="chatLog" class="chat-log"></div>
    <div class="chat-in">
      <input id="chatUser" type="text" value="Viewer" style="max-width:74px" title="Name">
      <input id="chatText" type="text" placeholder="Say something...">
      <button id="chatSend">Send</button>
    </div>
  </aside>
</main>

<script>
const $ = id => document.getElementById(id);
const viewerId = "v_" + Math.random().toString(36).slice(2, 10);
const canvas = $("view");
const ctx = canvas.getContext("2d");

let cbfOn = true, broadcasting = false, pubStream = null, lastSeq = 0;
let rxFrames = []; // [{ seq, ts, bytes, bitmap }]
let playHead = 0, lastRaf = performance.now();

$("cbfBtn").addEventListener("click", () => {
  cbfOn = !cbfOn;
  $("cbfBtn").textContent = cbfOn ? "CBF: ON" : "CBF: OFF";
  $("cbfBtn").classList.toggle("active", cbfOn);
});

// ---- Broadcast from Browser (getDisplayMedia -> CBF WebP POST) ----
$("goLiveBtn").addEventListener("click", async () => {
  try {
    pubStream = await navigator.mediaDevices.getDisplayMedia({ video: { frameRate: { ideal: 60 } }, audio: false });
    const vid = document.createElement("video");
    vid.srcObject = pubStream; vid.muted = true; await vid.play();
    const cap = document.createElement("canvas"); cap.width = 960; cap.height = 540;
    const cctx = cap.getContext("2d");

    broadcasting = true;
    $("goLiveBtn").style.display = "none";
    $("stopLiveBtn").style.display = "inline-block";
    await fetch("/api/live/start", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: $("titleIn").value.trim() || "MP5 Live", width: 960, height: 540 })
    });

    const t0 = performance.now();
    let busy = false;
    const pump = async (now) => {
      if (!broadcasting) return;
      if (!busy && vid.readyState >= 2) {
        busy = true;
        cctx.drawImage(vid, 0, 0, 960, 540);
        const blob = await new Promise(r => cap.toBlob(r, "image/webp", 0.72));
        if (blob) {
          const ts = (now - t0).toFixed(2);
          fetch(`/api/live/frame?ts=${ts}&hint=0`, { method: "POST", body: blob }).catch(() => {});
        }
        busy = false;
      }
      setTimeout(() => requestAnimationFrame(pump), 28);
    };
    requestAnimationFrame(pump);
    pubStream.getVideoTracks()[0].addEventListener("ended", endBroadcast);
  } catch {}
});

async function endBroadcast() {
  broadcasting = false;
  if (pubStream) { pubStream.getTracks().forEach(t => t.stop()); pubStream = null; }
  $("goLiveBtn").style.display = "inline-block";
  $("stopLiveBtn").style.display = "none";
  await fetch("/api/live/stop", { method: "POST" });
}
$("stopLiveBtn").addEventListener("click", endBroadcast);

// ---- Viewer: Poll Live Frames & Render with rAF CBF Blending ----
async function pollFrames() {
  try {
    const sr = await fetch(`/api/status?vid=${viewerId}`);
    const st = await sr.json();
    $("livePill").textContent = st.live ? "LIVE" : "OFFLINE";
    $("livePill").className = st.live ? "pill live" : "pill";
    $("viewerPill").textContent = `${st.viewers} watching`;
    $("stTitle").textContent = st.live ? st.title : "Stream offline — click Go Live to broadcast";

    if (st.latest_seq > lastSeq) {
      const fr = await fetch(`/api/frame/${st.latest_seq}`);
      if (fr.ok) {
        const ts = parseFloat(fr.headers.get("X-MP5-TS") || performance.now());
        const blob = await fr.blob();
        const bytes = new Uint8Array(await blob.arrayBuffer());
        const bmp = await createImageBitmap(blob);
        rxFrames.push({ seq: st.latest_seq, ts, bytes, bitmap: bmp });
        lastSeq = st.latest_seq;
        if (rxFrames.length > 90) {
          const old = rxFrames.shift();
          if (old.bitmap.close) old.bitmap.close();
        }
        if (rxFrames.length === 1) playHead = ts;
      }
    }

    const log = $("chatLog");
    log.innerHTML = st.chat.map(m => `<div class="chat-msg"><b>${m.u.replace(/[<>&]/g,"")}:</b> ${m.t.replace(/[<>&]/g,"")}</div>`).join("");
    log.scrollTop = log.scrollHeight;
  } catch {}
  setTimeout(pollFrames, 60);
}
pollFrames();

function render(now) {
  const dt = Math.max(0.5, now - lastRaf);
  lastRaf = now;

  if (rxFrames.length >= 2) {
    const newest = rxFrames[rxFrames.length - 1].ts;
    // Stay ~90ms behind live edge for smooth two-frame CBF blending
    const target = newest - 90;
    playHead += dt;
    if (Math.abs(playHead - target) > 250) playHead = target;

    let lo = 0, hi = rxFrames.length - 1;
    while (lo < hi - 1) {
      const mid = (lo + hi) >> 1;
      if (rxFrames[mid].ts <= playHead) lo = mid; else hi = mid;
    }
    const A = rxFrames[lo], B = rxFrames[hi];
    const u = Math.max(0, Math.min(1, (playHead - A.ts) / Math.max(1, B.ts - A.ts)));
    ctx.globalAlpha = 1.0;
    ctx.drawImage(A.bitmap, 0, 0, canvas.width, canvas.height);
    if (cbfOn && hi !== lo && u > 0.001) {
      ctx.globalAlpha = u;
      ctx.drawImage(B.bitmap, 0, 0, canvas.width, canvas.height);
      ctx.globalAlpha = 1.0;
    }
    $("stMeta").textContent = `CBF ${cbfOn ? "ON" : "OFF"} • ${Math.round(1000/dt)} Hz • u=${u.toFixed(2)} • ${rxFrames.length} frames buffered`;
  } else if (rxFrames.length === 1) {
    ctx.drawImage(rxFrames[0].bitmap, 0, 0, canvas.width, canvas.height);
  }
  requestAnimationFrame(render);
}
requestAnimationFrame(render);

// ---- Save Live Buffer Replay as REAL .mp5 File ----
$("dlReplayBtn").addEventListener("click", () => {
  if (!rxFrames.length) return;
  const t0 = rxFrames[0].ts;
  const dur = Math.max(0, Math.round(rxFrames[rxFrames.length - 1].ts - t0));
  let total = 24;
  for (const f of rxFrames) total += 13 + f.bytes.byteLength;
  const buf = new ArrayBuffer(total);
  const dv = new DataView(buf);
  const u8 = new Uint8Array(buf);
  u8.set([0x4D, 0x50, 0x35, 0x01], 0);
  dv.setUint16(4, 960, true); dv.setUint16(6, 540, true);
  dv.setUint32(8, dur, true); dv.setUint32(12, rxFrames.length, true);
  dv.setUint8(16, 0x03);
  let off = 24, prev = t0;
  for (const f of rxFrames) {
    dv.setFloat32(off, f.ts - t0, true); off += 4;
    dv.setFloat32(off, f.ts - prev, true); off += 4; prev = f.ts;
    dv.setUint8(off, 0); off += 1;
    dv.setUint32(off, f.bytes.byteLength, true); off += 4;
    u8.set(f.bytes, off); off += f.bytes.byteLength;
  }
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([u8], { type: "application/octet-stream" }));
  a.download = `mp5_live_replay_${Date.now()}.mp5`;
  document.body.appendChild(a); a.click(); a.remove();
});

// ---- Chat ----
async function sendChat() {
  const t = $("chatText").value.trim();
  if (!t) return;
  $("chatText").value = "";
  await fetch("/api/chat", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ u: $("chatUser").value.trim() || "Viewer", t })
  });
}
$("chatSend").addEventListener("click", sendChat);
$("chatText").addEventListener("keydown", e => { if (e.key === "Enter") sendChat(); });
</script>
</body>
</html>
"""


@app.route("/")
def index():
    return Response(HTML_PAGE, mimetype="text/html")


@app.route("/api/live/start", methods=["POST"])
def live_start():
    d = request.get_json(silent=True) or {}
    stream_state["live"] = True
    stream_state["title"] = str(d.get("title", "MP5 Live"))[:80]
    stream_state["frames"].clear()
    stream_state["seq"] = 0
    return jsonify({"ok": True})


@app.route("/api/live/stop", methods=["POST"])
def live_stop():
    stream_state["live"] = False
    return jsonify({"ok": True})


@app.route("/api/live/frame", methods=["POST"])
def live_frame():
    raw = request.get_data()
    if not raw:
        return jsonify({"ok": False}), 400
    ts = float(request.args.get("ts", time.time() * 1000.0))
    hint = int(request.args.get("hint", 0))
    stream_state["seq"] += 1
    stream_state["frames"].append((stream_state["seq"], ts, hint, raw))
    return jsonify({"ok": True, "seq": stream_state["seq"]})


@app.route("/api/frame/<int:seq>")
def get_frame(seq):
    for fseq, ts, hint, raw in reversed(stream_state["frames"]):
        if fseq == seq:
            return Response(raw, mimetype="image/webp", headers={"X-MP5-TS": str(ts), "X-MP5-HINT": str(hint)})
    return Response(status=404)


@app.route("/api/status")
def status():
    vid = request.args.get("vid", "")
    now = time.time()
    if vid:
        stream_state["viewers"][vid] = now
    stream_state["viewers"] = {k: v for k, v in stream_state["viewers"].items() if now - v < 8.0}
    return jsonify({
        "live": stream_state["live"],
        "title": stream_state["title"],
        "latest_seq": stream_state["seq"],
        "viewers": len(stream_state["viewers"]),
        "chat": list(stream_state["chat"]),
    })


@app.route("/api/chat", methods=["POST"])
def post_chat():
    d = request.get_json(silent=True) or {}
    u = str(d.get("u", "Viewer"))[:24]
    t = str(d.get("t", "")).strip()[:200]
    if t:
        stream_state["chat"].append({"u": u, "t": t})
    return jsonify({"ok": True})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8787))
    print(f"MP5 Live running at http://0.0.0.0:{port}")
    app.run(host="0.0.0.0", port=port, threaded=True)
