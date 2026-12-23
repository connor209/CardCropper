/*
 * CardCropper for CardUploader — the in-page panel.
 *
 * Runs inside the user's own logged-in carduploader.com tab, so every call is
 * made with their session, from CardUploader's own origin. UNOFFICIAL: these
 * are the endpoints the web app itself uses (read 21 Nov 2026), and can change
 * without notice. Check CardUploader's terms.
 *
 * What it does:
 *  - Copy the session (cookie) for CardCropper's read-only "CardUploader jobs".
 *  - Save job data (GET /jobs/{id}/data) and batch history (GET /jobs/history)
 *    as JSON files for CardCropper to read.
 *  - Save several ticked batches' job data as one file, read one at a time.
 *  - Apply a CardCropper change file: read the job fresh, show the diff
 *    (listed cards apart — edits to them push to eBay), and only on a click
 *    POST /inventory/batch a few cards at a time, stopping at the first error;
 *    then wait for eBay sync on listed cards, re-read, and report mismatches.
 *    Several change files (or CardCropper's push-together.json) are shown as
 *    one diff and applied batch by batch; a problem in one ends the run.
 *  - Add several batches to Automatic Inventory on eBay: CardUploader's own
 *    preview first (POST /inventory/platforms/preview), cards on HOLD never,
 *    and only on a second click POST /inventory/platforms, batch by batch.
 */
(function () {
  "use strict";
  // After the extension is reloaded, the panel from the old copy stays on the
  // page, still running the old code. If a panel is here but its extension
  // copy is gone (or it predates this check), remove it and start fresh.
  if (window.__ccPanel) {
    if (window.__ccAlive && window.__ccAlive()) return;
    window.__ccPanel.remove();
  }
  const VERSION = chrome.runtime.getManifest().version;
  const P = self.CCPush;
  const BASE = "https://carduploader.com/backend";
  const PER_REQUEST = 3;          // cards per POST
  const GAP_MS = 1200;            // between POSTs: a few cards a second
  const SYNC_TIMEOUT_MS = 180000; // eBay sync is usually 30-60 s

  // ------------------------------------------------------------ auth + API

  // CardUploader's session cookie is httpOnly, so the page cannot read it;
  // the extension's background worker can (cookies permission). The desktop
  // app needs it: the backend no longer accepts the Firebase token.
  async function sessionCookies() {
    const r = await chrome.runtime.sendMessage({ type: "cc-session-cookies" });
    if (!r || r.error) throw new Error((r && r.error) || "the extension could not read the session — reload it in chrome://extensions");
    if (!r.cookies) throw new Error("not signed in to CardUploader — sign in, then try again");
    return r.cookies;
  }

  async function api(method, path, body) {
    // Since late Nov 2026 the site signs in with its own session cookie and
    // sends X-Cu-Request: 1 on every backend call; a call without that header
    // is refused with 403 BAD_REQUEST_ORIGIN. Make the call the way the page does.
    const res = await fetch(BASE + path, {
      method,
      credentials: "include",
      headers: { "X-Cu-Request": "1", "Content-Type": "application/json", Accept: "application/json" },
      body: body ? JSON.stringify(body) : undefined
    });
    const text = await res.text();
    let data;
    try { data = text ? JSON.parse(text) : {}; } catch { data = { raw: text }; }
    if (!res.ok) throw new Error(`${method} ${path}: HTTP ${res.status} ${text.slice(0, 200)}`);
    if (data && data.success === false) throw new Error(`${method} ${path}: ${JSON.stringify(data).slice(0, 200)}`);
    return data;
  }

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  function download(name, obj) {
    const blob = new Blob([JSON.stringify(obj, null, 1)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  }

  function jobIdFromPage() {
    const m = location.href.match(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i);
    return m ? m[0] : "";
  }

  // ------------------------------------------------------------ panel

  const host = document.createElement("div");
  host.style.cssText = "position:fixed;top:12px;right:12px;z-index:2147483647;display:none";
  const shadow = host.attachShadow({ mode: "open" });
  shadow.innerHTML = `
  <style>
    :host { all: initial }
    * { box-sizing: border-box }
    [hidden] { display: none !important }
    .p { font: 13px/1.45 system-ui, sans-serif; color: #1b2130; background: #f5f6f9;
         width: min(780px, calc(100vw - 24px)); max-height: calc(100vh - 24px); display: flex;
         flex-direction: column; border: 1px solid #c9ced9; border-radius: 10px; overflow: hidden;
         box-shadow: 0 10px 36px rgba(20,28,50,.28) }
    .top { display: flex; align-items: center; gap: 8px; padding: 10px 14px; background: #fff;
           border-bottom: 1px solid #e3e6ed }
    h2 { font-size: 15px; margin: 0; flex: 1 }
    .body { overflow: auto; padding: 12px 14px; flex: 1; min-height: 0 }
    .foot { padding: 10px 14px; background: #fff; border-top: 1px solid #e3e6ed }
    .muted { color: #636b7d } .small { font-size: 12px; font-weight: normal }
    button, .pick { font: inherit; padding: 6px 12px; cursor: pointer; background: #fff; color: #1b2130;
             border: 1px solid #c9ced9; border-radius: 6px }
    button:hover, .pick:hover { background: #eef1f7 }
    button:disabled { opacity: .55; cursor: default }
    button:focus-visible, input:focus-visible, summary:focus-visible, .pick:focus-within { outline: 2px solid #3451c7; outline-offset: 1px }
    button.go { background: #1a7f37; border-color: #1a7f37; color: #fff; font-weight: 600; padding: 8px 18px }
    button.go:hover { background: #16692e }
    .x { border: 0; font-size: 18px; line-height: 1; padding: 4px 8px }
    .pick { display: inline-block; background: #3451c7; border-color: #3451c7; color: #fff; font-weight: 600 }
    .pick:hover { background: #2a43a8 }
    .pick.off { opacity: .55; pointer-events: none }
    #file { position: absolute; width: 1px; height: 1px; opacity: 0 }
    input[type=text] { font: inherit; width: 100%; padding: 6px 8px; margin: 2px 0 8px;
                       border: 1px solid #c9ced9; border-radius: 6px }
    details.box, .batch { background: #fff; border: 1px solid #e0e4ec; border-radius: 8px; margin-bottom: 10px }
    details.box > summary { padding: 8px 12px; cursor: pointer; font-weight: 600 }
    details.box > div { padding: 0 12px 12px }
    .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center }
    .tiles { display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0 }
    .tile { background: #fff; border: 1px solid #e0e4ec; border-radius: 8px; padding: 8px;
            flex: 1 0 auto; min-width: 70px; white-space: nowrap }
    .tile b { display: block; font-size: 17px; white-space: nowrap; line-height: 1.2; font-variant-numeric: tabular-nums }
    .tile.live { background: #fff4e5; border-color: #f1c98b }
    .tile.no { background: #fdecea; border-color: #f0b4ae }
    .seg { display: inline-flex; border: 1px solid #c9ced9; border-radius: 6px; overflow: hidden; margin-bottom: 10px }
    .seg button { border: 0; border-radius: 0; padding: 5px 12px }
    .seg button[aria-pressed=true] { background: #1b2130; color: #fff }
    .bhead { display: flex; align-items: center; gap: 10px; padding: 10px 12px }
    .bhead input { width: 16px; height: 16px; margin: 0 }
    .bname { font-size: 14px; font-weight: 700 }
    .bsum { flex: 1; min-width: 0 }
    .batch.left .bsum, .batch.left .cards { opacity: .45 }
    .fold { padding: 3px 9px; font-size: 12px }
    .pill { font-size: 11px; font-weight: 600; border-radius: 99px; padding: 2px 9px; white-space: nowrap;
            background: #e8ebf2; color: #434b5e }
    .pill.run { background: #dfe6ff; color: #2a43a8 } .pill.ok { background: #dcf3e2; color: #14632b }
    .pill.bad { background: #fbdcd8; color: #9c1f17 } .pill.live { background: #ffe2b8; color: #7a4600 }
    .sub { padding: 6px 12px; font-size: 12px; font-weight: 600; border-top: 1px solid #e9ecf2; background: #fafbfd }
    .sub.live { background: #fff4e5; color: #7a4600 } .sub.no { background: #fdecea; color: #9c1f17 }
    .card { display: grid; grid-template-columns: 74px minmax(0, 1fr) auto; gap: 10px; align-items: center;
            padding: 7px 12px; border-top: 1px solid #f0f2f6 }
    .sku { font-weight: 600; overflow-wrap: anywhere }
    .title { overflow-wrap: anywhere }
    .chg { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 6px; max-width: 380px }
    .c { background: #eef1f7; border-radius: 6px; padding: 2px 8px; white-space: nowrap; font-variant-numeric: tabular-nums }
    .c s { color: #636b7d } .c b { font-weight: 700 }
    .up { color: #14632b } .down { color: #9c1f17 }
    @media (max-width: 640px) {
      .card { grid-template-columns: 64px minmax(0, 1fr) }
      .chg { grid-column: 2; justify-content: flex-start }
      .bhead { flex-wrap: wrap } .bsum { flex-basis: 60% }
    }
    .jobs { max-height: 300px; overflow: auto; border: 1px solid #e0e4ec; border-radius: 6px; margin: 8px 0 }
    .job { display: grid; grid-template-columns: 18px minmax(0, 1fr) auto auto; gap: 10px; align-items: center;
           padding: 6px 10px; border-top: 1px solid #f0f2f6; cursor: pointer; user-select: none }
    .job:first-child { border-top: 0 }
    .job:hover { background: #f5f7fb } .job.on { background: #e9eeff }
    .job input { width: 16px; height: 16px; margin: 0 }
    .bar { height: 6px; background: #e3e6ed; border-radius: 9px; overflow: hidden; margin-bottom: 8px }
    .bar i { display: block; height: 100%; width: 0; background: #1a7f37; transition: width .3s }
    .bar.bad i { background: #b3261e }
    #say { flex: 1; min-width: 200px } .warn { color: #9c1f17 } .ok { color: #14632b }
    #log { font: 12px/1.5 ui-monospace, monospace; white-space: pre-wrap; overflow-wrap: anywhere }
  </style>
  <div class="p" role="dialog" aria-label="CardCropper">
    <div class="top">
      <h2>CardCropper <span class="muted small">v${VERSION}</span></h2>
      <button class="x" id="close" aria-label="Close">×</button>
    </div>
    <div class="body">
      <div class="row">
        <label class="pick" id="pick">Choose change file<input type="file" id="file" accept=".json" multiple></label>
        <span class="muted small" id="picked">push-together.json for several batches, or changes-….json for one. Nothing is sent until you press Apply.</span>
      </div>
      <div id="diff"></div>
      <details class="box" id="many" style="margin-top:10px">
        <summary>Several batches: save, or add to automatic inventory</summary>
        <div>
          <div class="row">
            <input type="text" id="find" placeholder="Find: PD, PJ, OM" aria-label="Find batches" style="flex:1;width:auto;margin:0">
            <button id="tickShown">Tick all shown</button>
            <button id="untick">Clear</button>
            <button id="relist">Refresh</button>
          </div>
          <label class="small" id="listedToo" hidden><input type="checkbox" id="showListed"> <span></span></label>
          <div class="jobs" id="jobs" hidden></div>
          <div class="row">
            <button class="go" id="saveMany" disabled>Save job data</button>
            <button id="addMany" disabled>Add to automatic inventory…</button>
            <span class="muted small" id="manySay" role="status" style="flex:1"></span>
          </div>
        </div>
      </details>
      <details class="box" id="tools" open style="margin-top:10px">
        <summary>Job data and token</summary>
        <div>
          <label class="muted small" for="job">Batch (job) id</label>
          <input type="text" id="job" placeholder="job uuid">
          <div class="row">
            <button id="saveJob">Save job data</button>
            <button id="saveHistory">Save batch history</button>
            <button id="copyToken">Copy token for CardCropper</button>
          </div>
        </div>
      </details>
      <details class="box" id="logBox" hidden><summary>Log</summary><div id="log"></div></details>
    </div>
    <div class="foot" id="foot" hidden>
      <div class="bar" id="bar" hidden><i></i></div>
      <div class="row"><span id="say" role="status"></span><span id="act" class="row"></span></div>
    </div>
  </div>`;
  document.documentElement.appendChild(host);
  window.__ccPanel = host;
  window.__ccAlive = () => { try { return !!chrome.runtime.id; } catch { return false; } };
  const $ = (id) => shadow.getElementById(id);
  const log = (msg, cls) => {
    const line = document.createElement("div");
    if (cls) line.className = cls;
    line.textContent = msg;
    $("log").appendChild(line);
    $("logBox").hidden = false;
    if (cls || !pending.length) $("logBox").open = true;   // something to read, or nothing else to look at
  };
  const el = (tag, cls, text, ...kids) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    e.append(...kids);
    return e;
  };
  const count = (n, one, many) => `${n} ${n === 1 ? one : many || one + "s"}`;
  // [{ id, name, plan, change, view, on, pill, box }], one per batch, in the order they are applied.
  let pending = [];
  $("job").value = jobIdFromPage();
  $("close").onclick = () => { host.style.display = "none"; };

  chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
    if (msg && msg.type === "cc-toggle") {
      host.style.display = host.style.display === "none" ? "block" : "none";
      if (!$("job").value) $("job").value = jobIdFromPage();
      // On a page that is not one batch (Previous Batches), the list is what is wanted.
      if (host.style.display !== "none" && !jobIdFromPage() && !pending.length) $("many").open = true;
      reply({ ok: true });
    }
  });

  $("saveJob").onclick = async () => {
    const id = $("job").value.trim();
    if (!id) return log("enter the batch's job id (open the batch; it is in the address)", "warn");
    try {
      const data = await api("GET", `/jobs/${id}/data`);
      data.jobId = data.jobId || id;
      download(`job-${data.jobName || id}.json`, data);
      log(`saved job data: ${P.cards(data).length} card(s)`, "ok");
    } catch (e) { log(e.message, "warn"); }
  };

  // For CardCropper's "CardUploader jobs" window: it lists and fetches jobs
  // read-only with this tab's session. CardCropper keeps it in memory only;
  // signing out of CardUploader ends it.
  $("copyToken").onclick = async () => {
    try {
      await api("GET", "/jobs/history");            // check the session works first
      await navigator.clipboard.writeText(await sessionCookies());
      log("session token copied — paste it into CardCropper (Tools → CardUploader jobs). " +
          "It works until you sign out of CardUploader.", "ok");
    } catch (e) { log(e.message, "warn"); }
  };

  $("saveHistory").onclick = async () => {
    try {
      const data = await P.allJobs((path) => api("GET", path));
      download("carduploader-history.json", data);
      log(`saved batch history (${data.jobs.length} batches) — use it in CardCropper's Batch & price tab`, "ok");
    } catch (e) { log(e.message, "warn"); }
  };

  // ------------------------------------------------------------ several batches' job data

  let jobs = null;                // [{ id, name, created, cards, row, tick }], once listed
  let lastTicked = -1;
  let working = false;            // listing, or saving
  const manySay = (text, cls = "muted") => { $("manySay").className = `${cls} small`; $("manySay").textContent = text; };
  const ticked = () => (jobs || []).filter((j) => j.tick.checked);
  const shown = () => (jobs || []).filter((j) => !j.row.hidden);

  function manyTotals() {
    const n = ticked().length;
    for (const j of jobs || []) { j.row.classList.toggle("on", j.tick.checked); j.tick.disabled = working; }
    $("saveMany").textContent = n ? `Save job data for ${count(n, "batch", "batches")}` : "Save job data";
    $("saveMany").disabled = $("addMany").disabled = working || !n;
    for (const id of ["relist", "tickShown", "untick"]) $(id).disabled = working;
  }

  function filterJobs() {
    const want = $("find").value.toLowerCase().split(",").map((w) => w.trim()).filter(Boolean);
    for (const j of jobs || []) {
      j.row.hidden = (j.listed && !$("showListed").checked)
        || (want.length > 0 && !want.some((w) => j.name.toLowerCase().startsWith(w)));
    }
    lastTicked = -1;
  }

  async function listJobs() {
    if (working) return;
    working = true;
    manyTotals();
    manySay("Reading your batches…");
    try {
      const keep = new Set(ticked().map((j) => j.id));
      const found = P.jobsIn(await P.allJobs((path) => api("GET", path),
        (n, of) => manySay(`Reading your batches… ${n}${of ? ` of ${of}` : ""}`)));
      $("jobs").innerHTML = "";
      jobs = found.map((j) => {
        const tick = el("input");
        tick.type = "checkbox";
        tick.checked = keep.has(j.id);
        const row = el("label", "job", null, tick, el("b", "", j.name),
                       el("span", "muted small", j.cards ? count(j.cards, "card") : ""),
                       el("span", "muted small", j.created ? new Date(j.created).toLocaleDateString("en-GB") : ""));
        const job = { ...j, row, tick };
        tick.onclick = (ev) => {
          const list = shown();
          const at = list.indexOf(job);
          if (ev.shiftKey && lastTicked >= 0) {
            for (let i = Math.min(at, lastTicked); i <= Math.max(at, lastTicked); i++) list[i].tick.checked = tick.checked;
          }
          lastTicked = at;
          manySay("");
          manyTotals();
        };
        $("jobs").append(row);
        return job;
      });
      const listed = jobs.filter((j) => j.listed).length;
      $("jobs").hidden = !jobs.length;
      $("listedToo").hidden = !listed;
      $("listedToo").querySelector("span").textContent = `Show the ${listed} marked listed too`;
      filterJobs();
      manySay(jobs.length ? `${count(jobs.length - listed, "batch", "batches")} not listed. Shift-click ticks a run of them.` : "CardUploader lists no batches.");
    } catch (e) { manySay(`Could not list your batches: ${e.message}`, "warn"); }
    working = false;
    manyTotals();
  }

  $("many").addEventListener("toggle", () => { if ($("many").open && !jobs) listJobs(); });
  $("relist").onclick = listJobs;
  $("find").oninput = filterJobs;
  $("showListed").onchange = filterJobs;
  $("tickShown").onclick = () => { shown().forEach((j) => { j.tick.checked = true; }); manySay(""); manyTotals(); };
  $("untick").onclick = () => { (jobs || []).forEach((j) => { j.tick.checked = false; }); manySay(""); manyTotals(); };

  // One file for them all: Chrome asks before a page's second download, and
  // drops the rest without a word if that was ever refused.
  $("saveMany").onclick = async () => {
    const todo = ticked();
    const twice = todo.find((j, i) => todo.some((k, n) => n < i && k.name.toLowerCase() === j.name.toLowerCase()));
    if (twice) return manySay(`Two ticked batches are called ${twice.name}, and CardCropper keeps one job per name. Untick one.`, "warn");
    working = true;
    manyTotals();
    const got = [];
    const failed = [];
    for (let i = 0; i < todo.length; i++) {
      const j = todo[i];
      manySay(`Reading ${j.name} (${i + 1} of ${todo.length}). Keep this tab open.`);
      try {
        if (i) await sleep(400);
        const data = await api("GET", `/jobs/${j.id}/data`);
        if (!P.cards(data).length) throw new Error("no cards in its data");
        data.jobId = data.jobId || j.id;
        data.jobName = data.jobName || j.name;
        got.push(data);
        j.tick.checked = false;            // what is still ticked is what is still to save
      } catch (e) {
        failed.push(`${j.name}: ${e.message}`);
        if (/HTTP (401|403|429)/.test(e.message)) {      // nor would the rest be answered
          if (i + 1 < todo.length) failed.push(`not tried: ${todo.slice(i + 1).map((k) => k.name).join(", ")}`);
          break;
        }
      }
    }
    if (got.length === 1) download(`job-${got[0].jobName}.json`, got[0]);
    else if (got.length) download(`carduploader-jobs-${got.length}-batches.json`, { kind: "cardcropper-jobs", jobs: got });
    const saved = got.length ? `Saved ${count(got.length, "batch", "batches")} to Downloads. In CardCropper: CardUploader jobs… → Collect from Downloads.` : "Nothing saved.";
    manySay(failed.length ? `${saved} Not saved (still ticked): ${failed.join("; ")}` : saved, failed.length ? "warn" : "ok");
    working = false;
    manyTotals();
  };

  // ------------------------------------------------------------ apply

  $("file").onchange = async (ev) => {
    $("diff").innerHTML = "";
    $("log").textContent = "";
    $("logBox").hidden = true;
    $("logBox").open = false;
    $("foot").hidden = true;
    pending = [];
    const picked = [...ev.target.files];
    ev.target.value = "";      // the same file, written again, can be picked again
    if (!picked.length) return;
    $("picked").textContent = `Reading ${picked.map((f) => f.name).join(", ")}…`;
    try {
      const files = P.changeFiles(await Promise.all(picked.map(async (f) => JSON.parse(await f.text()))));
      files.forEach(remember);
      if (files.length === 1) {
        const id = files[0].jobId || $("job").value.trim();
        if (!id) throw new Error("the change file has no jobId and none is entered above");
        if ($("job").value.trim() && files[0].jobId && files[0].jobId !== $("job").value.trim()) {
          throw new Error(`the file is for job ${files[0].jobId}, not the one entered above`);
        }
        $("job").value = id;
      }
      const batches = [];
      for (const change of files) {
        const id = change.jobId || $("job").value.trim();
        const name = change.jobName || id;
        log(`reading ${files.length > 1 ? name : "the job"} fresh…`);
        const plan = P.plan(change, await api("GET", `/jobs/${id}/data`));
        batches.push({ id, name, change, plan, view: P.overview(plan), on: plan.items.length > 0 });
      }
      pending = batches;
      $("picked").textContent = picked.map((f) => f.name).join(", ");
      $("tools").open = false;
      $("many").open = false;
      $("logBox").open = false;
      showDiff();
    } catch (e) {
      $("picked").textContent = "Nothing was sent. Choose another file, or see the log below.";
      log(e.message, "warn");
    }
  };

  // ------------------------------------------------------------ what will change

  const pounds = (v) => (v === "" || v == null || !isFinite(Number(v)) ? "no price" : `£${Number(v).toFixed(2)}`);
  const signed = (v) => `${v < 0 ? "−" : "+"}£${Math.abs(v).toFixed(2)}`;

  /** "NM → LP" as one chip. */
  function chip(label, old, value, extra) {
    const c = el("span", "c", null, el("span", "muted", label ? `${label} ` : ""), el("s", "", old), " → ", el("b", "", value));
    if (extra) c.append(" ", extra);
    return c;
  }

  function cardRow(c) {
    const chg = el("div", "chg");
    if (c.condition) chg.append(chip("", String(c.condition.old || "none"), c.condition.value));
    if (c.variant) chg.append(chip("", c.variant.old || "none", c.variant.value));
    if (c.price) {
      const d = (Number(c.price.value) || 0) - (Number(c.price.old) || 0);
      const known = Number(c.price.old) > 0 && Number(c.price.value) > 0;
      chg.append(chip("", pounds(c.price.old), pounds(c.price.value),
                      known ? el("span", d < 0 ? "down" : "up", signed(d)) : null));
    }
    if (!chg.childNodes.length && !c.newTitle) chg.append(el("span", "muted small", "already as the file has it"));
    const title = el("div", "title", c.title);
    if (c.newTitle) title.append(el("div", "muted small", `New title: ${c.newTitle}`));
    return el("div", "card", null, el("span", "sku", c.sku), title, chg);
  }

  function parts(n) {
    return [n.price && count(n.price, "price"), n.condition && count(n.condition, "condition"),
            n.variant && count(n.variant, "variant")].filter(Boolean).join(" · ") || "nothing to change";
  }

  function batchBox(b) {
    const { cards, n } = b.view;
    b.box = el("section", "batch");
    b.tick = el("input");
    b.tick.type = "checkbox";
    b.tick.checked = b.on;
    b.tick.disabled = !b.plan.items.length;
    b.tick.setAttribute("aria-label", `Include ${b.name}`);
    b.tick.onchange = () => { b.on = b.tick.checked; b.box.classList.toggle("left", !b.on); setPill(b, b.on ? "Ready" : "Left out"); totals(); };
    b.pill = el("span", "pill");
    setPill(b, b.plan.items.length ? "Ready" : "Nothing to send");
    const sum = el("div", "bsum", null, el("div", "bname", b.name),
                   el("div", "muted small", `${count(n.cards, "card")} · ${parts(n)}`));
    const list = el("div", "cards");
    const fold = el("button", "fold", "Hide cards");
    fold.setAttribute("aria-expanded", "true");
    b.fold = (shut) => { list.hidden = shut; fold.textContent = shut ? "Show cards" : "Hide cards"; fold.setAttribute("aria-expanded", String(!shut)); };
    fold.onclick = () => b.fold(!list.hidden);
    const head = el("div", "bhead", null, b.tick, sum);
    if (n.listed) head.append(el("span", "pill live", `${n.listed} live`));
    head.append(b.pill, fold);
    const group = (kind, cls, title, rows) => {
      if (!rows.length) return;
      const g = el("div", "", null, el("div", `sub ${cls}`, title), ...rows);
      g.dataset.kind = kind;
      list.append(g);
    };
    const live = cards.filter((c) => c.listed);
    const switches = live.some((c) => c.variant);
    group("live", "live", "Live on eBay: these changes go straight to your listings"
          + (switches ? ". A variant switch ends, creates or merges listings" : ""), live.map(cardRow));
    group("new", "", "Not listed yet", cards.filter((c) => !c.listed).map(cardRow));
    group("no", "no", "Not sent: these no longer match CardUploader, or cannot be changed",
          b.plan.refused.map((r) => el("div", "card", null, el("span", "sku", r.sku),
                                       el("div", "title", r.reason), el("div", "chg", null, el("span", "c", r.field)))));
    b.box.append(head, list);
    return b.box;
  }

  function setPill(b, text, cls = "") { b.pill.className = `pill ${cls}`; b.pill.textContent = text; }
  const chosen = () => pending.filter((b) => b.on && b.plan.items.length);
  const total = (list, key) => list.reduce((s, b) => s + b.view.n[key], 0);

  function showDiff() {
    const d = $("diff");
    d.innerHTML = "";
    d.append(el("div", "tiles"));
    const kinds = [["all", "Everything", 1], ["live", "Live on eBay", total(pending, "listed")],
                   ["no", "Not sent", total(pending, "refused")]].filter((k) => k[2]);
    if (kinds.length > 1) {
      const seg = el("div", "seg");
      for (const [kind, label] of kinds) {
        const b = el("button", "", label);
        b.setAttribute("aria-pressed", String(kind === "all"));
        b.onclick = () => {
          for (const x of seg.children) x.setAttribute("aria-pressed", String(x === b));
          for (const p of pending) {
            const groups = [...p.box.querySelectorAll("[data-kind]")];
            for (const g of groups) g.hidden = kind !== "all" && g.dataset.kind !== kind;
            p.box.hidden = kind !== "all" && groups.every((g) => g.hidden);
            if (kind !== "all") p.fold(false);
          }
        };
        seg.append(b);
      }
      d.append(seg);
    }
    for (const b of pending) d.append(batchBox(b));
    // Many cards in several batches: the batches first, their cards on a click.
    if (pending.length > 1 && total(pending, "cards") > 40) pending.forEach((b) => b.fold(true));
    $("foot").hidden = false;
    $("bar").hidden = true;
    totals();
  }

  /** The tiles and the Apply button, for the batches ticked. */
  function totals() {
    const on = chosen();
    const tiles = $("diff").querySelector(".tiles");
    tiles.innerHTML = "";
    const tile = (value, label, cls = "") => tiles.append(el("div", `tile ${cls}`, null, el("b", "", value), el("span", "muted small", label)));
    const cards = total(on, "cards");
    const live = total(on, "listed");
    const refused = total(pending, "refused");
    tile(on.length, on.length === 1 ? "batch" : "batches");
    tile(cards, cards === 1 ? "card" : "cards");
    tile(total(on, "price"), "prices");
    tile(total(on, "condition"), "conditions");
    tile(total(on, "variant"), "variants");
    if (total(on, "price")) tile(signed(total(on, "value")), "price change");
    if (live) tile(live, "live on eBay", "live");
    if (refused) tile(refused, "not sent", "no");
    $("act").innerHTML = "";
    if (!cards && pending.length && !pending.some((b) => b.plan.items.length)) $("act").append(addButton(pending));
    if (!cards) return say(pending.some((b) => b.plan.items.length) ? "Tick a batch to send it." : "Nothing to apply.");
    say(live ? `${count(live, "card is", "cards are")} live: applying changes your eBay listings.`
      : "None of these cards is live on eBay yet.");
    const go = el("button", "go", `Apply ${count(cards, "card")}` + (pending.length > 1 ? ` in ${count(on.length, "batch", "batches")}` : ""));
    go.onclick = () => {
      go.remove();
      busy(true);
      applyAll(chosen());
    };
    $("act").append(go);
  }

  function say(text, cls = "") { $("say").className = cls; $("say").textContent = text; }

  function busy(on) {
    $("file").disabled = on;
    $("pick").classList.toggle("off", on);
    for (const b of pending) b.tick.disabled = true;
  }

  function progress(sent, all, bad) {
    $("bar").hidden = false;
    $("bar").classList.toggle("bad", !!bad);
    $("bar").firstElementChild.style.width = `${Math.round((100 * sent) / all)}%`;
  }

  // One batch after another. Anything wrong with one — an error, or a card
  // that does not read back as sent — and the batches after it are not begun.
  async function applyAll(todo) {
    const all = total(todo, "cards");
    let sent = 0;
    let stopped = "";
    const jobsNow = [];
    const receipts = [];
    for (const b of todo) setPill(b, "Waiting");
    progress(0, all);
    for (let i = 0; i < todo.length; i++) {
      const b = todo[i];
      if (todo.length > 1) log(`${b.name} (${i + 1} of ${todo.length})`);
      say(`Sending ${b.name}${todo.length > 1 ? ` (${i + 1} of ${todo.length})` : ""}. Keep this tab open.`);
      setPill(b, "Sending", "run");
      let r = { sent: 0, ok: false, why: "" };
      try {
        // The batches before it took minutes: be sure this one is still as
        // it was when its diff was shown.
        if (i > 0) {
          const now = P.plan(b.change, await api("GET", `/jobs/${b.id}/data`));
          if (JSON.stringify([now.items, now.rows]) !== JSON.stringify([b.plan.items, b.plan.rows])) {
            throw new Error(`${b.name} has changed in CardUploader since its diff was shown, so nothing was sent for it — pick the file again`);
          }
        }
        r = await applyOne(b, (n) => {
          progress(sent + n, all);
          setPill(b, `Sending ${n} / ${b.plan.items.length}`, "run");
        });
      } catch (e) { r.why = e.message; log(`STOPPED: ${e.message}`, "warn"); }
      sent += r.sent;
      if (r.tried) {
        receipts.push(P.receipt(b, r));
        if (r.job) jobsNow.push({ ...r.job, jobId: r.job.jobId || b.id, jobName: b.name });
      }
      if (!r.ok) {
        stopped = `${b.name}: ${r.why}`;
        setPill(b, r.sent ? `Stopped at ${r.sent} / ${b.plan.items.length}` : "Stopped", "bad");
        const after = todo.slice(i + 1);
        after.forEach((x) => setPill(x, "Not begun"));
        if (after.length) log(`not begun: ${after.map((x) => x.name).join(", ")}`, "warn");
        break;
      }
      setPill(b, r.synced ? "Done ✓" : "Done, eBay sync unconfirmed", r.synced ? "ok" : "live");
      if (todo.length > 1) b.fold(true);
    }
    progress(stopped ? sent : all, all, stopped);
    if (stopped) say(`Stopped after ${count(sent, "card")}. ${stopped}`, "warn");
    else say(`Done: ${count(sent, "card")} sent, and read back as sent.`, "ok");
    busy(false);
    if (receipts.length) {
      const save = () => download(`carduploader-jobs-pushed-${receipts.length === 1 ? receipts[0].jobName.replace(/[^\w-]+/g, "_") : `${receipts.length}-batches`}.json`,
                                  { kind: "cardcropper-jobs", jobs: jobsNow, receipts });
      save();
      log("saved what was pushed to Downloads. In CardCropper: Batches → Collect from Downloads", "ok");
      offerReceipt(save);
    }
    if (sent) offerReload();
    if (!stopped && sent) $("act").prepend(addButton(pending.filter((b) => todo.includes(b) || !b.plan.items.length)));
  }

  /** Send one batch, wait for eBay, read it back: { sent, ok, synced, why }. `onSent(n)` as cards go. */
  async function applyOne(b, onSent) {
    const { id, plan } = b;
    const reqs = P.requests(id, plan.tcg, plan.items, PER_REQUEST);
    let sent = 0;
    let why = "";
    let synced = true;
    let now = null;
    for (const body of reqs) {
      try {
        const res = await api("POST", "/inventory/batch", body);
        if (res && Array.isArray(res.failed) && res.failed.length) {
          throw new Error(`CardUploader reported failures: ${JSON.stringify(res.failed).slice(0, 200)}`);
        }
        sent += body.cards.length;
        log(`sent ${sent} / ${plan.items.length}`);
        onSent(sent);
      } catch (e) {
        log(`STOPPED at the first error: ${e.message}`, "warn");
        log(`${sent} card(s) were sent before it; nothing after it was.`, "warn");
        why = e.message;
        break;
      }
      await sleep(GAP_MS);
    }
    const listedIds = plan.items.slice(0, sent).filter((x) => x.listed).map((x) => x.inventoryId);
    if (listedIds.length) {
      setPill(b, "Waiting for eBay", "run");
      synced = await waitForSync(listedIds);
    }
    setPill(b, "Checking", "run");
    log("re-reading the job…");
    try {
      const job = await api("GET", `/jobs/${id}/data`);
      now = job;
      const bad = P.verify(plan.items.slice(0, sent), job);
      if (!bad.length) log(`verified: all ${sent} card(s) read back as sent`);
      for (const m of bad) log(`MISMATCH ${m.sku} ${m.field}: sent "${m.sent}", now "${m.now}"`, "warn");
      if (bad.length) why = why || `${count(bad.length, "change")} did not read back as sent (see the log)`;
    } catch (e) { log(`could not re-read: ${e.message}`, "warn"); why = why || "could not read it back to check"; }
    return { tried: true, sent, ok: !why, synced, why, job: now };
  }

  // The page loaded the batch before these edits and does not know about
  // them: it still shows the old values until it is reloaded, and editing a
  // card from that stale view is how a correct price gets typed over.
  /** Chrome drops a page's second download if that was ever refused, so it can be saved again. */
  function offerReceipt(save) {
    const b = el("button", "", "Save receipt again");
    b.title = "What was pushed, for CardCropper's Batches page. It should be in Downloads already.";
    b.onclick = save;
    $("act").append(b);
  }
  function offerReload() {
    const b = el("button", "", "Reload page");
    b.onclick = () => location.reload();
    $("act").append(el("span", "warn small", "This page still shows the OLD values: reload before editing here."), b);
  }

  // ------------------------------------------------------------ add to Automatic Inventory

  // What CardCropper said of each batch in its last change file: which cards
  // are on HOLD or not priced. Kept in this browser, the newest 80 batches.
  const KEEP = "cardcropper-batches";
  const kept = () => { try { return JSON.parse(localStorage.getItem(KEEP)) || {}; } catch { return {}; } };
  function remember(change) {
    const rec = P.record(change);
    if (!rec) return;
    const all = kept();
    if (all[change.jobId] && all[change.jobId].at > rec.at) return;      // an older file, picked again
    all[change.jobId] = rec;
    const newest = Object.entries(all).sort((a, b) => (a[1].at < b[1].at ? 1 : -1)).slice(0, 80);
    try { localStorage.setItem(KEEP, JSON.stringify(Object.fromEntries(newest))); }
    catch { log("could not keep which cards are on HOLD: adding these to automatic inventory will warn you", "warn"); }
  }

  let placing = null;      // { batches, set, combine, threshold } while its review is on screen
  const goes = (b) => (b.cards || []).filter((c) => c.state === "in" || (c.state === "ask" && b.ask));
  const picked = () => placing.batches.filter((b) => b.on && goes(b).length);
  const worth = (list) => list.reduce((s, c) => s + c.price, 0);

  function addButton(batches) {
    const list = batches.map((b) => ({ id: b.id, name: b.name }));
    const b = el("button", "", "Add to automatic inventory…");
    b.onclick = () => startPlacing(list);
    return b;
  }

  $("addMany").onclick = () => startPlacing(ticked().map((j) => ({ id: j.id, name: j.name })));

  function hold(on) { working = on; manyTotals(); busy(on); }

  async function startPlacing(list) {
    if (working || !list.length) return;
    pending = [];
    placing = null;
    $("diff").innerHTML = "";
    $("act").innerHTML = "";
    $("log").textContent = "";
    $("logBox").hidden = true;
    $("bar").hidden = true;
    $("foot").hidden = false;
    $("many").open = $("tools").open = false;
    hold(true);
    try {
      say("Reading your settings…");
      const set = P.placementSettings(await api("GET", "/user/settings"));
      const recs = kept();
      const batches = [];
      for (const [i, j] of list.entries()) {
        say(`Reading ${j.name} (${i + 1} of ${list.length}). Nothing is sent yet.`);
        const b = { ...j, rec: recs[j.id] || null, ask: false, on: false };
        try {
          if (i) await sleep(300);
          Object.assign(b, P.placement(await api("GET", `/jobs/${j.id}/data`), b.rec));
          b.base = b.cards;
        } catch (e) { b.error = e.message; }
        batches.push(b);
      }
      placing = { batches, set, combine: set.combine, threshold: set.threshold };
      await previewAll();
      for (const b of batches) b.on = !b.error && !b.notes.length && goes(b).length > 0;
      showPlacing();
    } catch (e) { placing = null; say(`Nothing was sent. ${e.message}`, "warn"); }
    hold(false);
  }

  /** CardUploader's own answer to what adding each batch would do. Changes nothing there. */
  async function previewAll() {
    const targets = P.placementTargets(placing.combine, placing.threshold);
    for (const b of placing.batches) {
      if (!b.base) continue;
      const ids = b.base.filter((c) => c.state !== "out").map((c) => c.id);
      say(`Asking CardUploader what adding ${b.name} would do…`);
      try {
        b.cards = ids.length ? P.withPreview(b.base, await api("POST", "/inventory/platforms/preview", { inventoryIds: ids, targets })) : b.base;
        b.error = "";
      } catch (e) { b.error = e.message; b.cards = []; b.on = false; }
    }
  }

  function showPlacing() {
    const d = $("diff");
    d.innerHTML = "";
    d.append(el("div", "tiles"));
    const both = el("input");
    both.type = "checkbox";
    both.checked = placing.combine;
    const from = el("input");
    from.type = "text";
    from.inputMode = "decimal";
    from.value = placing.threshold || "";
    from.placeholder = "no limit";
    from.disabled = !placing.combine;
    from.style.cssText = "width:80px;margin:0";
    from.setAttribute("aria-label", "Cards at or above this price get their own listing");
    const again = async () => {
      const t = from.value.trim().replace(/^£/, "");
      if (t && !(Number(t) > 0)) { from.value = placing.threshold || ""; return say(`${t} is not a price.`, "warn"); }
      placing.combine = both.checked;
      placing.threshold = t ? Number(t) : null;
      hold(true);
      both.disabled = from.disabled = true;
      $("act").innerHTML = "";
      await previewAll();
      hold(false);
      showPlacing();
    };
    both.onchange = again;
    from.onchange = again;
    d.append(el("div", "row", null, el("label", "", null, both, " Combine identical cards"),
                el("label", "", null, "Own listing from £ ", from),
                el("span", "muted small", placing.set.remembered ? "As you chose last time on CardUploader." : "Check these: CardUploader has no last choice of yours for eBay.")));
    d.append(el("div", "", null));
    d.lastChild.style.height = "10px";
    for (const b of placing.batches) d.append(placeBox(b));
    placeTotals();
  }

  function placeBox(b) {
    b.box = el("section", "batch");
    b.tick = el("input");
    b.tick.type = "checkbox";
    b.tick.setAttribute("aria-label", `Include ${b.name}`);
    b.pill = el("span", "pill");
    const sum = el("div", "muted small");
    const list = el("div", "cards");
    const fold = el("button", "fold");
    b.fold = (shut) => { list.hidden = shut; fold.textContent = shut ? "Show cards" : "Hide cards"; fold.setAttribute("aria-expanded", String(!shut)); };
    fold.onclick = () => b.fold(!list.hidden);
    const row = (c, right) => el("div", "card", null, el("span", "sku", c.sku), el("div", "title", c.title), el("div", "muted small", right));
    b.draw = () => {
      const go = goes(b);
      b.tick.checked = b.on = b.on && go.length > 0;
      b.tick.disabled = !go.length;
      b.box.classList.toggle("left", !b.on);
      sum.textContent = b.error ? "" : `${count(go.length, "card")} to add · £${worth(go).toFixed(2)}`
        + (b.rec ? ` · change file of ${b.rec.at.slice(0, 16).replace("T", " ")}` : "");
      setPill(b, b.error ? "Cannot be read" : !go.length ? "Nothing to add" : b.on ? "Ready" : "Left out", b.error ? "bad" : "");
      list.innerHTML = "";
      const out = (b.cards || []).filter((c) => c.state === "out");
      const ask = (b.cards || []).filter((c) => c.state === "ask");
      if (out.length) list.append(el("div", "sub no", `Not added (${out.length})`), ...out.map((c) => row(c, c.why)));
      if (ask.length) {
        const also = el("input");
        also.type = "checkbox";
        also.checked = b.ask;
        also.onchange = () => { b.ask = also.checked; if (b.ask && !b.notes.length) b.on = true; b.draw(); placeTotals(); };
        list.append(el("label", "sub live", null, also, ` CardCropper held back ${count(ask.length, "card")}. Tick to add at CardUploader's price and condition.`), ...ask.map((c) => row(c, `${c.why} · ${c.condition} · ${pounds(c.price)}`)));
        list.lastChild.parentNode.querySelector("label.sub").style.display = "block";
      }
      const going = go.filter((c) => c.state === "in");
      if (going.length) list.append(el("div", "sub", `To add (${going.length})`), ...going.map((c) => row(c, `${c.condition} · ${pounds(c.price)}${c.combined ? " · combined" : ""}`)));
    };
    b.tick.onchange = () => { b.on = b.tick.checked; b.draw(); placeTotals(); };
    b.box.append(el("div", "bhead", null, b.tick, el("div", "bsum", null, el("div", "bname", b.name), sum), b.pill, fold));
    for (const n of [b.error, ...(b.notes || [])].filter(Boolean)) b.box.append(el("div", "sub no", n));
    if (b.inHand && b.inHand.length) b.box.append(el("div", "sub live", `NM at £15 or more, not marked checked in hand: ${P.some(b.inHand)}`));
    b.box.append(list);
    b.draw();
    const held = (b.cards || []).filter((c) => c.why === "on HOLD").map((c) => c.sku);
    if (held.length) b.box.insertBefore(el("div", "sub", `On HOLD, will not be added: ${P.some(held, 20)}`), list);
    b.fold(placing.batches.length > 1);
    return b.box;
  }

  function placeTotals() {
    const on = picked();
    const cards = on.flatMap(goes);
    const tiles = $("diff").querySelector(".tiles");
    tiles.innerHTML = "";
    const tile = (value, label, cls = "") => tiles.append(el("div", `tile ${cls}`, null, el("b", "", value), el("span", "muted small", label)));
    tile(on.length, on.length === 1 ? "batch" : "batches");
    tile(cards.length, "cards to add", placing.set.goLive ? "live" : "");
    tile(`£${worth(cards).toFixed(2)}`, "total price");
    const left = placing.batches.reduce((s, b) => s + (b.cards || []).filter((c) => c.state === "ask" ? !b.ask : c.state === "out").length, 0);
    if (left) tile(left, "not added", "no");
    $("act").innerHTML = "";
    if (!cards.length) return say("Nothing is ticked to add.");
    const what = `${count(cards.length, "card")} in ${count(on.length, "batch", "batches")}`;
    say(placing.set.goLive ? "Go live on add is ON in CardUploader: these are listed on eBay straight away."
      : "Go live on add is off in CardUploader: these wait as Not listed until you mark them Listed.");
    const go = el("button", "go", `Add ${what}…`);
    go.onclick = () => {
      $("act").innerHTML = "";
      say(placing.set.goLive ? `This lists ${what} on eBay now, £${worth(cards).toFixed(2)} in all. Go ahead?` : `Add ${what} to automatic inventory?`, "warn");
      const yes = el("button", "go", placing.set.goLive ? "Yes, list them on eBay" : "Yes, add them");
      const no = el("button", "", "Cancel");
      no.onclick = placeTotals;
      yes.onclick = () => { $("act").innerHTML = ""; placeAll(picked()); };
      $("act").append(no, yes);
    };
    $("act").append(go);
  }

  const asShown = (list) => JSON.stringify(list.map((c) => [c.id, c.title, c.price, c.condition, c.variant]));

  // One batch after another; anything unexpected ends the run. A request that
  // fails is never sent again: CardUploader may have acted on it.
  async function placeAll(todo) {
    const { set, combine, threshold } = placing;
    const all = todo.reduce((s, b) => s + goes(b).length, 0);
    const jobsNow = [];
    let added = 0;
    let stopped = "";
    const told = [];
    hold(true);
    for (const x of $("diff").querySelectorAll("input")) x.disabled = true;
    for (const b of todo) setPill(b, "Waiting");
    progress(0, all);
    for (const [i, b] of todo.entries()) {
      const cards = goes(b);
      say(`Adding ${b.name} (${i + 1} of ${todo.length}). Keep this tab open.`);
      setPill(b, "Adding", "run");
      let sent = false;
      try {
        if (P.placementSettings(await api("GET", "/user/settings")).goLive !== set.goLive) throw new Error("Go live on add was changed since you looked, so nothing was sent for it");
        const now = new Map(P.placement(await api("GET", `/jobs/${b.id}/data`), b.rec).cards.map((c) => [c.id, c]));
        const same = cards.map((c) => now.get(c.id)).filter((c) => c && c.state !== "out");
        if (asShown(same) !== asShown(cards)) throw new Error("it has changed in CardUploader since you looked, so nothing was sent for it");
        sent = true;
        const r = P.placementResult(await api("POST", "/inventory/platforms", { inventoryIds: cards.map((c) => c.id), targets: P.placementTargets(combine, threshold) }), cards.length);
        added += r.added;
        log(`${b.name}: ${r.added} of ${cards.length} added`);
        for (const [why, n] of Object.entries(r.refused)) told.push(`${b.name}: ${n} not added, ${why}`);
        if (r.noFreeCopy) told.push(`${b.name}: ${n1(r.noFreeCopy)} not for sale yet, held by an order or quantity 0`);
        if (r.notLive) told.push(`${b.name}: ${n1(r.notLive)} added but not listed yet: mark them Listed on CardUploader`);
        if (r.login) throw new Error("eBay refused CardUploader's sign-in: reconnect it in Configuration > eBay");
        const end = await settle(b, cards, set.goLive);
        if (end.job) jobsNow.push({ ...end.job, jobId: end.job.jobId || b.id, jobName: b.name });
        if (end.say) told.push(`${b.name}: ${end.say}`);
        setPill(b, r.added < cards.length ? `Added ${r.added} of ${cards.length}` : end.marked ? "Added, batch marked listed ✓" : "Added ✓", r.added < cards.length ? "live" : "ok");
      } catch (e) {
        stopped = `${b.name}: ${e.message}` + (sent ? ". Some of its cards may have been added: look in Automatic Inventory before trying it again" : "");
        setPill(b, "Stopped", "bad");
        todo.slice(i + 1).forEach((x) => setPill(x, "Not begun"));
        log(`STOPPED: ${stopped}`, "warn");
        if (i + 1 < todo.length) log(`not begun: ${todo.slice(i + 1).map((x) => x.name).join(", ")}`, "warn");
        break;
      }
      progress(added, all);
    }
    progress(stopped ? added : all, all, stopped);
    told.forEach((t) => log(t, "warn"));
    if (stopped) say(`Stopped after ${count(added, "card")}. ${stopped}`, "warn");
    else say(`${count(added, "card")} added.${set.goLive ? " eBay takes a few minutes: Automatic Inventory shows each listing's state." : ""}${told.length ? " See the log for what was not." : ""}`, told.length ? "warn" : "ok");
    hold(false);
    if (jobsNow.length) {
      const save = () => download(`carduploader-jobs-listed-${jobsNow.length === 1 ? jobsNow[0].jobName.replace(/[^\w-]+/g, "_") : `${jobsNow.length}-batches`}.json`, { kind: "cardcropper-jobs", jobs: jobsNow });
      save();
      log("saved the batches as they now are to Downloads. In CardCropper: Batches → Collect from Downloads", "ok");
      offerReceipt(save);
    }
    if (added) offerReload();
    placing = null;
  }

  const n1 = (n) => count(n, "card");

  /**
   * Read a batch back and, when every unsold card in it is listed, mark the
   * batch itself listed, as its tick on Previous Batches does. That tick lists
   * EVERY card, so it is never touched while one is left out.
   */
  async function settle(b, cards, goLive) {
    let job = null;
    const ids = new Set(cards.map((c) => c.id));
    try {
      for (let i = 0; i < 5; i++) {
        await sleep(2000);
        job = await api("GET", `/jobs/${b.id}/data`);
        if (!goLive || P.cards(job).every((c) => !ids.has(String(c.inventoryId)) || c.status === "listed" || c.status === "sold")) break;
      }
      if (!goLive) return { job };
      const not = P.cards(job).filter((c) => c.status !== "listed" && c.status !== "sold");
      if (not.length) return { job, say: `not marked as listed, ${n1(not.length)} in it not listed (${P.some(not.map((c) => c.sku))})` };
      const would = await api("POST", "/listings/mark-listed/count", { jobId: b.id, listed: true });
      // It could only bring back a sold card: every other one is listed already.
      if (P.cards(job).some((c) => c.status === "sold") && (would.capped || would.liveTotal !== 0)) return { job, say: "not marked as listed: CardUploader says that would list more cards. Mark it yourself on Previous Batches" };
      await api("POST", "/listings/mark-listed", { jobId: b.id, listed: true });
      return { job, marked: true };
    } catch (e) { return { job, say: `added, but could not check it or mark it listed: ${e.message}` }; }
  }

  async function waitForSync(ids) {
    log(`waiting for eBay sync on ${ids.length} listed card(s)…`);
    const start = Date.now();
    let last = {};
    while (Date.now() - start < SYNC_TIMEOUT_MS) {
      try {
        last = P.syncStatuses(await api("POST", "/automatic-inventory/row-sync-status", { cardIds: ids }));
      } catch (e) { log(`sync status: ${e.message}`, "warn"); return false; }
      const states = ids.map((i) => last[i] || "unknown");
      if (states.every((s) => /^synced$/i.test(s))) { log("eBay: all synced"); return true; }
      if (states.some((s) => /fail|error/i.test(s))) break;
      await sleep(5000);
    }
    for (const i of ids) {
      if (!/^synced$/i.test(last[i] || "")) log(`eBay sync for ${i}: ${last[i] || "unknown"}`, "warn");
    }
    return false;
  }
})();
