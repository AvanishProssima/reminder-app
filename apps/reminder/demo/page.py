"""The demo console page: one HTML file, no build step, no external assets."""

# ruff: noqa: E501

HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Reminder App — live demo</title>
<style>
  :root { --bg:#0b1020; --panel:#121a30; --line:#22305a; --text:#e6ecff; --muted:#8ea0c8;
          --ok:#2dd4a7; --warn:#f5b942; --bad:#f26d6d; --info:#5aa7ff; --accent:#a78bfa; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--text); font:14px/1.45 ui-sans-serif,system-ui,Segoe UI,Roboto,sans-serif; }
  header { display:flex; align-items:baseline; gap:16px; padding:18px 26px 10px; border-bottom:1px solid var(--line); }
  header h1 { margin:0; font-size:18px; letter-spacing:.2px; }
  header .sub { color:var(--muted); font-size:13px; }
  header .clock { margin-left:auto; color:var(--muted); font-variant-numeric:tabular-nums; }
  main { display:grid; grid-template-columns: 1.5fr 1fr; gap:18px; padding:18px 26px 40px; }
  section { background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:14px 16px; }
  section h2 { margin:0 0 10px; font-size:12px; text-transform:uppercase; letter-spacing:1.2px; color:var(--muted); }
  .occ { border:1px solid var(--line); border-radius:10px; padding:10px 12px; margin-bottom:10px; background:#0e1530; }
  .occ .row { display:flex; align-items:center; gap:10px; }
  .occ .who { font-weight:600; }
  .occ .id { color:var(--muted); font-size:12px; font-variant-numeric:tabular-nums; }
  .badge { padding:2px 9px; border-radius:999px; font-size:12px; font-weight:600; border:1px solid transparent; }
  .s-scheduled{background:#1b2548;color:var(--info)} .s-revalidating{background:#1b2548;color:var(--info)}
  .s-effect_releasing{background:#3a2a12;color:var(--warn)} .s-delivery_pending{background:#3a2a12;color:var(--warn)}
  .s-delivered,.s-read,.s-provider_accepted{background:#123044;color:var(--info)}
  .s-satisfied{background:#0f3a30;color:var(--ok)} .s-escalation_evaluated{background:#3a1230;color:var(--accent)}
  .s-cancelled,.s-suppressed,.s-failed{background:#3a1a1a;color:var(--bad)} .s-planned{background:#1b2548;color:var(--muted)}
  .flag { font-size:11px; color:var(--warn); margin-left:auto; }
  .flag.b { color:var(--ok); }
  .actions { display:flex; gap:6px; flex-wrap:wrap; margin-top:8px; }
  button { background:#1a2547; color:var(--text); border:1px solid var(--line); border-radius:8px; padding:5px 10px; font-size:12px; cursor:pointer; }
  button:hover { background:#243363; } button:disabled { opacity:.4; cursor:default; }
  .phone { background:#0a0f22; border:1px solid var(--line); border-radius:16px; padding:12px; min-height:170px; }
  .phone .bar { color:var(--muted); font-size:12px; margin-bottom:10px; display:flex; justify-content:space-between; }
  .msg { background:#17255a; border-radius:12px 12px 12px 3px; padding:8px 11px; margin:6px 0; max-width:92%; font-size:13px; }
  .msg .meta { color:var(--muted); font-size:11px; margin-top:3px; }
  .empty { color:var(--muted); font-style:italic; }
  ol.timeline { margin:0; padding-left:18px; font-size:12.5px; color:var(--muted); }
  ol.timeline li { padding:2px 0; } ol.timeline li b { color:var(--text); font-weight:600; }
  ol.timeline li:last-child b { color:var(--ok); }
  .legend { color:var(--muted); font-size:12px; margin-top:8px; }
  .cycle { display:flex; gap:6px; flex-wrap:wrap; margin:4px 0 10px; }
  .cycle span { font-size:11px; padding:2px 8px; border-radius:999px; background:#0e1530; border:1px solid var(--line); color:var(--muted); }
  .cycle span.on { color:var(--text); border-color:var(--accent); }
</style>
</head>
<body>
<header>
  <h1>Reminder App</h1>
  <span class="sub">Recipient Occurrence workflow · one Temporal workflow per recipient · demo</span>
  <span class="clock" id="clock"></span>
</header>
<main>
  <section>
    <h2>Occurrences</h2>
    <div class="cycle" id="cycle"></div>
    <div id="occurrences"></div>
  </section>
  <section>
    <h2>WhatsApp <span style="color:var(--muted);font-weight:400">(delivery seam)</span></h2>
    <div class="phone" id="phone"><div class="empty">No messages yet.</div></div>
    <h2 style="margin-top:16px">Lifecycle events</h2>
    <ol class="timeline" id="timeline"></ol>
    <div class="legend">Provider events are not acknowledgement: a reminder completes only on a business acknowledgement.</div>
  </section>
</main>
<script>
const ORDER = ["scheduled","revalidating","effect_releasing","delivery_pending","delivered","read","satisfied"];
let last = null;
const el = (id) => document.getElementById(id);

async function tick() {
  let s; try { s = await (await fetch("/demo/state")).json(); } catch { return; }
  last = s;
  el("clock").textContent = new Date(s.now).toLocaleTimeString();
  const occ = s.occurrences[0];
  el("cycle").innerHTML = ORDER.map(k => `<span class="${occ && (ORDER.indexOf(occ.state) >= ORDER.indexOf(k) || occ.state === k) ? "on" : ""}">${k}</span>`).join("");

  el("occurrences").innerHTML = s.occurrences.map(o => `
    <div class="occ">
      <div class="row">
        <span class="badge s-${o.state}">${o.state}</span>
        <span class="who">${o.person.replace("person_", "")}</span>
        ${o.escalated_from ? '<span class="badge s-escalation_evaluated">escalation</span>' : ""}
        <span class="id">${o.id.slice(0,8)}</span>
        <span class="flag ${o.boundary ? "b" : ""}">${o.boundary ? "effect boundary crossed" : "pre-boundary"}</span>
      </div>
      ${o.escalated_from ? "" : `
      <div class="actions">
        <button onclick="act('delivered')" ${o.boundary ? "" : "disabled"}>provider: delivered</button>
        <button onclick="act('read')" ${o.boundary ? "" : "disabled"}>provider: read</button>
        <button onclick="ack()" ${["delivery_pending","delivered","read"].includes(o.state) ? "" : "disabled"}>acknowledge</button>
        <button onclick="cancelOcc()" ${o.boundary ? "disabled" : ""}>cancel</button>
      </div>`}
    </div>`).join("") || '<div class="empty">No occurrences.</div>';

  el("phone").innerHTML = s.messages.length ? s.messages.map(m => `
    <div class="msg">Reminder: tender <b>${m.intent}</b> is due.<div class="meta">to ${m.to.replace("person_","")} · invocation …${m.invocation}</div></div>`).join("")
    : '<div class="empty">No messages yet.</div>';

  el("timeline").innerHTML = s.events.slice(-12).map(e => `<li><b>${e.type}</b> · ${new Date(e.at).toLocaleTimeString()}</li>`).join("");
}

const id = () => last && last.occurrences[0] && last.occurrences[0].id;
async function post(path, body) {
  const o = id(); if (!o) return;
  await fetch(`/demo/occurrences/${o}${path}`, { method: "POST", headers: {"content-type":"application/json"}, body: body ? JSON.stringify(body) : undefined });
  tick();
}
const act = (outcome) => post("/provider", { outcome });
const ack = () => post("/acknowledge");
const cancelOcc = () => post("/cancel");
tick(); setInterval(tick, 700);
</script>
</body>
</html>
"""
