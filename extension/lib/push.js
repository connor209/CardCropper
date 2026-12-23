/*
 * CardCropper push — pure logic, no DOM, no network.
 *
 * Turns a CardCropper change file into the exact per-card bodies CardUploader's
 * batch page sends to POST /inventory/batch (captured 21 Nov 2026), and checks
 * a re-read job against what was sent.
 *
 * Rules:
 *  - Only SKUs in the change file are touched, and only the fields named.
 *  - `_delta: true` on every card: only the fields sent change.
 *  - Condition and variant edits carry the rebuilt title and the TCGplayer SKU
 *    for the new variant x condition, as the page does. The title is the
 *    CURRENT title with only the variant words and/or the trailing condition
 *    code swapped — never rebuilt from scratch (title configs differ per game).
 *  - A change whose "old" value no longer matches CardUploader is refused (the
 *    card changed since the file was written).
 *  - Yu-Gi-Oh prices never go below £1.99.
 *
 * Loaded as a content script (globals) and by node for tests (module.exports).
 */
(function (root) {
  "use strict";

  const CONDITION_NAMES = {
    NM: "Near Mint", LP: "Lightly Played", MP: "Moderately Played",
    HP: "Heavily Played", DMG: "Damaged"
  };
  const CODES = Object.keys(CONDITION_NAMES);
  const YGO_MIN_PRICE = 1.99;

  // How a variant can be spelled in a title. Normal / Unlimited are often not
  // in the title at all, so a switch AWAY from them inserts the new words
  // before the condition code; a switch TO them removes the old words.
  const VARIANT_SPELLINGS = {
    "reverse holofoil": ["Reverse Holofoil", "Reverse Holo"],
    "holofoil": ["Holofoil", "Holo"],
    "1st edition": ["1st Edition", "1st Ed"],
    "unlimited": ["Unlimited"],
    "normal": ["Normal"],
    "cosmos holofoil": ["Cosmos Holofoil", "Cosmos Holo", "Cosmos"],
    "1st edition holofoil": ["1st Edition Holofoil", "1st Edition Holo"],
    "unlimited holofoil": ["Unlimited Holofoil", "Unlimited Holo"]
  };
  const SILENT_VARIANTS = new Set(["normal", "unlimited"]);
  const CODE_AT_END = /(\s)(NM|LP|MP|HP|DMG)\s*$/;

  function cards(job) {
    if (Array.isArray(job)) return job;
    return (job && job.results && job.results.cards) || (job && job.cards) || [];
  }

  function gameOfTcg(tcg) {
    const t = String(tcg || "").toLowerCase();
    if (t.includes("yugioh") || t.includes("yu-gi-oh")) return "yugioh";
    if (t.includes("mtg") || t.includes("magic")) return "mtg";
    return "pokemon";
  }

  function conditionCode(c) {
    const t = String(c || "").trim();
    if (CODES.includes(t.toUpperCase())) return t.toUpperCase();
    for (const [code, name] of Object.entries(CONDITION_NAMES)) {
      if (name.toLowerCase() === t.toLowerCase()) return code;
    }
    return null;
  }

  function escapeRe(s) {
    return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function spellings(variant) {
    const key = String(variant || "").trim().toLowerCase();
    const list = VARIANT_SPELLINGS[key] || [String(variant || "").trim()];
    return [...list].sort((a, b) => b.length - a.length);
  }

  /** The title with its trailing condition code swapped. Throws if it has none. */
  function swapCondition(title, code) {
    if (!CODE_AT_END.test(title)) throw new Error(`title has no trailing condition code: "${title}"`);
    return title.replace(CODE_AT_END, `$1${code}`);
  }

  /** The title with the old variant's words swapped for the new one's. */
  function swapVariant(title, oldVariant, newVariant) {
    const newWords = spellings(newVariant)[0];
    const oldKey = String(oldVariant || "").trim().toLowerCase();
    for (const s of spellings(oldVariant)) {
      const re = new RegExp(`(^|\\s)${escapeRe(s)}(?=\\s|$)`, "i");
      // Swapped, never dropped — even to Normal / Unlimited: the page wrote
      // "Unlimited" into KH54's title ("… Japanese Unlimited NM").
      if (re.test(title)) return title.replace(re, `$1${newWords}`);
    }
    if (SILENT_VARIANTS.has(oldKey)) {
      if (!CODE_AT_END.test(title)) throw new Error(`title has no trailing condition code: "${title}"`);
      return title.replace(CODE_AT_END, ` ${newWords}$1$2`);
    }
    throw new Error(`cannot find "${oldVariant}" in the title "${title}" — edit this card by hand`);
  }

  /** The TCGplayer SKU for variant x condition from the card's skus[]. */
  function tcgplayerSku(card, variant, code) {
    const name = CONDITION_NAMES[code];
    const hit = (card.skus || []).find((s) =>
      String(s.variant || "").toLowerCase() === String(variant || "").toLowerCase() &&
      String(s.condition || "").toLowerCase() === name.toLowerCase());
    if (!hit) throw new Error(`no TCGplayer SKU for ${variant} / ${name}`);
    return hit.sku;
  }

  function samePrice(a, b) {
    if ((a === "" || a == null) && (b === "" || b == null)) return true;
    return Math.abs(Number(a) - Number(b)) < 0.005;
  }

  /**
   * Plan a push. Returns { tcg, game, items, refused, rows } where
   *  items:   [{ sku, inventoryId, listed, body }] — one /inventory/batch card each
   *  refused: [{ sku, field, reason }]
   *  rows:    [{ sku, field, old, value, listed }] — the diff to show
   */
  function plan(changeFile, job) {
    if (!changeFile || changeFile.kind !== "cardcropper-changes") {
      throw new Error("not a CardCropper change file");
    }
    const tcg = (job && job.settings && job.settings.tcg) || changeFile.tcg || "";
    const game = changeFile.game || gameOfTcg(tcg);
    const bySku = new Map(cards(job).map((c) => [c.sku, c]));
    const perSku = new Map();
    const refused = [];
    for (const ch of changeFile.changes || []) {
      if (!["price", "condition", "variant"].includes(ch.field)) {
        refused.push({ sku: ch.sku, field: ch.field, reason: "unknown field" });
        continue;
      }
      const card = bySku.get(ch.sku);
      if (!card) {
        refused.push({ sku: ch.sku, field: ch.field, reason: "SKU not in this job" });
        continue;
      }
      if (!perSku.has(ch.sku)) perSku.set(ch.sku, { card, changes: {} });
      const entry = perSku.get(ch.sku);
      if (entry.changes[ch.field]) {
        refused.push({ sku: ch.sku, field: ch.field, reason: "changed twice in one file" });
        continue;
      }
      entry.changes[ch.field] = ch;
    }

    const items = [];
    const rows = [];
    for (const [sku, { card, changes }] of perSku) {
      try {
        const body = { inventoryId: card.inventoryId, _delta: true };
        const listed = card.status === "listed";
        const curCode = conditionCode(card.condition);
        let variant = card.variant;
        let code = curCode;
        let title = card.title;

        const p = changes.price;
        if (p) {
          if (p.old !== "" && p.old != null && !samePrice(p.old, card.price)) {
            throw new Error(`price is £${card.price} in CardUploader, the file expected £${p.old}`);
          }
          if (p.value !== "" && !(Number(p.value) > 0)) throw new Error(`price "${p.value}"`);
          if (game === "yugioh" && p.value !== "" && Number(p.value) < YGO_MIN_PRICE) {
            throw new Error(`Yu-Gi-Oh price £${p.value} is below £${YGO_MIN_PRICE.toFixed(2)}`);
          }
          body.price = p.value === "" ? "" : Number(p.value).toFixed(2);
          rows.push({ sku, field: "price", old: card.price, value: body.price, listed });
        }
        const v = changes.variant;
        if (v) {
          if (v.old && String(v.old).toLowerCase() !== String(card.variant).toLowerCase()) {
            throw new Error(`variant is ${card.variant} in CardUploader, the file expected ${v.old}`);
          }
          title = swapVariant(title, card.variant, v.value);
          variant = v.value;
          body.variant = v.value;
          body.variants = [v.value];
          rows.push({ sku, field: "variant", old: card.variant, value: v.value, listed });
        }
        const c = changes.condition;
        if (c) {
          const target = conditionCode(c.value);
          if (!target) throw new Error(`condition "${c.value}"`);
          if (c.old && conditionCode(c.old) !== curCode) {
            throw new Error(`condition is ${card.condition} in CardUploader, the file expected ${c.old}`);
          }
          title = swapCondition(title, target);
          code = target;
          body.condition = target;
          body.wasOptimized = false;
          rows.push({ sku, field: "condition", old: card.condition, value: target, listed });
        }
        if (v || c) {
          if (!code) throw new Error(`current condition "${card.condition}" is not on the scale`);
          body.tcgplayer_sku = tcgplayerSku(card, variant, code);
          body.title = title;
          rows.push({ sku, field: "title", old: card.title, value: title, listed });
        }
        items.push({ sku, inventoryId: card.inventoryId, listed, title: card.title, body });
      } catch (err) {
        for (const f of Object.keys(changes)) refused.push({ sku, field: f, reason: err.message });
      }
    }
    return { tcg, game, items, refused, rows };
  }

  /**
   * The change files in what was picked: each a change file, or CardCropper's
   * push-together.json holding several. Alone, a file may leave its job to the
   * panel; with others, each must name its own, and no job may come twice.
   */
  function changeFiles(picked) {
    const files = picked.flatMap((f) => (f && f.kind === "cardcropper-changes-set" ? f.files || [] : [f]));
    if (!files.length) throw new Error("no change files in there");
    const seen = new Set();
    for (const f of files) {
      if (!f || f.kind !== "cardcropper-changes") throw new Error("not a CardCropper change file");
      if (files.length === 1) break;
      const name = f.jobName || f.jobId || "one of them";
      if (!f.jobId) throw new Error(`the change file for ${name} has no jobId: apply it on its own`);
      if (seen.has(f.jobId)) throw new Error(`${name} is in there twice: pick one change file per batch`);
      seen.add(f.jobId);
    }
    return files;
  }

  /** What CardCropper's Batches page keeps of one batch's push: which file, how far, and if it held. */
  function receipt(b, r) {
    return { jobId: b.id, jobName: b.name, changesCreated: b.change.created || "", at: new Date().toISOString(),
             sent: r.sent, of: b.plan.items.length, refused: overview(b.plan).n.refused, ok: r.ok, synced: r.synced, why: r.why || "" };
  }

  /**
   * A plan as the panel shows it: one entry per card to be edited, with only
   * what really differs — { sku, title, listed, price?, condition?, variant?,
   * newTitle? }, each change { old, value } — and the counts for its heading.
   * `same` counts cards whose file asks for what CardUploader already has.
   */
  function overview(plan) {
    const by = new Map(plan.items.map((x) => [x.sku, { sku: x.sku, title: x.title || "", listed: x.listed }]));
    const n = { cards: plan.items.length, listed: 0, price: 0, condition: 0, variant: 0,
                refused: new Set(plan.refused.map((r) => r.sku)).size, same: 0, value: 0 };
    for (const r of plan.rows) {
      const c = by.get(r.sku);
      if (!c) continue;                 // a row of a card refused further on
      const differs = r.field === "price" ? !samePrice(r.old, r.value)
        : r.field === "condition" ? conditionCode(r.old) !== r.value
          : String(r.old || "").toLowerCase() !== String(r.value || "").toLowerCase();
      if (!differs) continue;
      if (r.field === "title") { c.newTitle = r.value; continue; }
      c[r.field] = { old: r.old, value: r.value };
      n[r.field] += 1;
      // A first price is not a rise.
      if (r.field === "price" && Number(r.old) > 0) n.value += (Number(r.value) || 0) - Number(r.old);
    }
    const list = [...by.values()];
    n.listed = list.filter((c) => c.listed).length;
    n.same = list.filter((c) => !c.price && !c.condition && !c.variant && !c.newTitle).length;
    return { cards: list, n };
  }

  /**
   * [{ id, name, created, cards, listed }] from a batch history, newest first.
   * `created` is a time in ms, or 0. Reads it as cu_jobs.jobs_in does.
   */
  function jobsIn(history) {
    const found = [];
    const seen = new Set();
    (function walk(node) {
      if (!node || typeof node !== "object") return;
      if (Array.isArray(node)) return node.forEach(walk);
      const id = node.jobId || node.id || node._id;
      const name = node.jobName || node.job_name || ("id" in node || "jobId" in node ? node.name : "")
        || (node.jobId && node.settings && node.settings.sku_prefix) || "";
      if (typeof name === "string" && name && id && !seen.has(String(id))) {
        seen.add(String(id));
        const cards = node.cardCount || node.cards || (node.results && node.results.totalCards);
        found.push({ id: String(id), name, cards: Array.isArray(cards) ? cards.length : Number(cards) || 0,
                     created: new Date(node.createdAt || node.created || node.date || 0).getTime() || 0,
                     listed: node.listed === true });
      }
      for (const [k, v] of Object.entries(node)) if (k !== "cards" && k !== "results") walk(v);
    })(history);
    return found.sort((a, b) => b.created - a.created);
  }

  /**
   * Every batch, from the Previous Batches page's own list, a page at a time:
   * { jobs, complete: true }. (`/jobs/history` answers with only the latest.)
   * `get(path)` reads one page. A list with some missing would hand out batch
   * codes already used, so it is counted against the total, and throws.
   */
  async function allJobs(get, onPage) {
    const jobs = [];
    const seen = new Set();
    let total = null;
    for (let page = 1; page < 1000; page++) {
      const res = await get(`/jobs/history/view?tab=batches&listed=all&sort=date&order=desc&page=${page}`);
      if (!res || !Array.isArray(res.jobs)) throw new Error("CardUploader's batch list is not in the form expected: its site may have changed");
      if (res.totals && res.totals.batches != null) total = res.totals.batches;
      const fresh = res.jobs.filter((j) => !seen.has(j.jobId || j.id));
      fresh.forEach((j) => seen.add(j.jobId || j.id));
      jobs.push(...fresh);
      if (onPage) onPage(jobs.length, total);
      if (!fresh.length || (total != null && jobs.length >= total)) break;
    }
    if (total == null || jobs.length < total) {
      throw new Error(`CardUploader gave ${jobs.length} of ${total == null ? "?" : total} batches. Try again in a moment`);
    }
    return { jobs, complete: true };
  }

  // ------------------------------------------------------------ Automatic Inventory (eBay)

  const AUTO_SOURCE = "ebay_automatic";     // fixed price, not a variation listing

  // Why CardUploader would not add a card, in its own words (its site, 23 Dec 2026).
  const SKIPPED = {
    already_enrolled: "already in Automatic Inventory", variation_managed: "managed by a variation listing",
    sold: "sold", no_catalog_sku: "not matched to CardUploader's catalogue", pricing_job: "a pricing-only card",
    ebay_item_linked: "already linked to an eBay listing",
    active_feed: "in an eBay upload still being processed", zero_quantity_group: "quantity is 0", no_title: "it has no title",
    playset: "a playset"
  };

  /** What a change file says of its batch, to keep until the batch is listed. Null if it says nothing of cards held back. */
  function record(change) {
    if (!Array.isArray(change.leftOut) || !change.jobId) return null;
    const want = {};
    for (const c of change.changes || []) (want[c.sku] = want[c.sku] || {})[c.field] = c.value;
    return { at: change.created || "", leftOut: change.leftOut, inHand: change.inHand || [], want };
  }

  /** How the user adds cards to eBay: their settings, and what they chose last time. */
  function placementSettings(res) {
    const known = ["automaticGoLiveOnAdd", "addToInventoryLastPlatforms", "automaticEbayInventory"];
    const s = [res, res && res.settings, res && res.data, res && res.data && res.data.settings]
      .find((x) => x && typeof x === "object" && known.some((k) => k in x));
    if (!s) throw new Error("could not read your Automatic Inventory settings, so whether cards go live at once is not known");
    if (s.automaticEbayInventory === false) throw new Error("Automatic eBay Inventory is off in CardUploader (Configuration > eBay)");
    const last = (s.addToInventoryLastPlatforms || {}).ebay || {};
    const mine = last.state === "automatic" && last.source === AUTO_SOURCE;
    const at = Number(last.combineThreshold);
    return { goLive: s.automaticGoLiveOnAdd !== false, remembered: mine,
             combine: !(mine && last.independentListings === true), threshold: mine && at > 0 ? at : null };
  }

  function placementTargets(combine, threshold) {
    const ebay = { state: "automatic", source: AUTO_SOURCE };
    if (!combine) ebay.independentListings = true;
    else if (threshold > 0) ebay.combineThreshold = threshold;
    return { ebay };
  }

  /**
   * A batch's cards, before any go to eBay: { cards, notes, known }. Each card
   * is { sku, id, title, price, state, why } where `state` is "in", "ask"
   * (CardCropper held it back: only on the user's word) or "out" (never sent).
   * `rec` is record()'s answer, or null if this browser has none.
   */
  function placement(job, rec) {
    const held = new Map(((rec && rec.leftOut) || []).map((x) => [x.sku, x]));
    const list = cards(job).map((c) => {
      const h = held.get(c.sku);
      const card = { sku: c.sku, id: c.inventoryId ? String(c.inventoryId) : "", title: c.title || "", price: Number(c.price) || 0,
                     condition: conditionCode(c.condition) || c.condition || "", variant: c.variant || "", state: "in", why: "" };
      const out = (why, state = "out") => Object.assign(card, { state, why });
      if (c.status === "sold") return out("sold");
      if (h && h.hold) return out("on HOLD");
      if (c.status === "listed") return out("already listed");
      if (!card.id) return out("not saved in CardUploader yet");
      if (!(card.price > 0)) return out("no price");
      if (h) return out(h.why, "ask");
      return card;
    });
    const notes = [];
    if (!rec) notes.push("This browser has no CardCropper change file for this batch, so it cannot tell which cards are on HOLD or not priced.");
    else {
      const bySku = new Map(cards(job).map((c) => [c.sku, c]));
      const off = Object.entries(rec.want).filter(([sku, w]) => {
        const c = bySku.get(sku);
        return c && (("price" in w && !samePrice(w.price, c.price)) || (w.condition && conditionCode(w.condition) !== conditionCode(c.condition))
          || (w.variant && String(w.variant).toLowerCase() !== String(c.variant).toLowerCase()));
      }).map(([sku]) => sku);
      if (off.length) notes.push(`Not as your last change file has them: ${some(off)}. Apply the change file first.`);
    }
    const hand = list.filter((c) => c.state !== "out" && rec && rec.inHand.includes(c.sku)).map((c) => c.sku);
    return { cards: list, notes, inHand: hand };
  }

  function some(skus, n = 8) { return skus.slice(0, n).join(", ") + (skus.length > n ? ` and ${skus.length - n} more` : ""); }

  /** CardUploader's preview put on the cards: only those it would add to eBay stay to be sent. */
  function withPreview(list, res) {
    if (!res || !Array.isArray(res.preview)) throw new Error("CardUploader's preview is not in the form expected: its site may have changed");
    const says = new Map();
    for (const p of res.preview) if (p.platform === "ebay") for (const c of p.cards || []) says.set(String(c.id), c);
    return list.map((c) => {
      if (c.state === "out") return c;
      const p = says.get(c.id);
      if (p && p.action === "enroll") return { ...c, combined: p.shape === "combined" };
      return { ...c, state: "out", why: !p ? "CardUploader's preview does not mention it"
        : p.action === "skip" ? SKIPPED[p.reason] || String(p.reason || "skipped by CardUploader") : `CardUploader would "${p.action}" it` };
    });
  }

  /** The answer to adding `n` cards: { added, notLive, refused, login }. Throws if it does not say. */
  function placementResult(res, n) {
    const r = res && Array.isArray(res.results) && res.results.find((x) => x.platform === "ebay");
    if (!r || (!r.groups && !(r.rejected || []).length)) throw new Error("CardUploader did not say what it did with them");
    const g = r.groups || {};
    const num = (k) => Number(g[k]) || 0;
    const why = {};
    for (const x of r.rejected || []) { const t = SKIPPED[x.reason] || String(x.reason); why[t] = (why[t] || 0) + 1; }
    return { added: Math.min(n, ["updated", "listed", "waiting", "noFreeCopy", "notLive", "alreadyAdded"].reduce((s, k) => s + num(k), 0)),
             notLive: num("notLive"), noFreeCopy: num("noFreeCopy"), refused: why, login: !!r.loginRefused };
  }

  /** Request bodies for POST /inventory/batch, `per` cards each. */
  function requests(jobId, tcg, items, per = 3) {
    const out = [];
    for (let i = 0; i < items.length; i += per) {
      out.push({ jobId, jobType: "ungraded", tcg, cards: items.slice(i, i + per).map((x) => x.body),
                 photoEditMarks: true });
    }
    return out;
  }

  /** Compare a re-read job with what was sent. Returns [{ sku, field, sent, now }]. */
  function verify(items, job) {
    const bySku = new Map(cards(job).map((c) => [c.sku, c]));
    const bad = [];
    for (const { sku, body } of items) {
      const card = bySku.get(sku);
      if (!card) { bad.push({ sku, field: "*", sent: "", now: "missing" }); continue; }
      if ("price" in body && !samePrice(body.price, card.price)) {
        bad.push({ sku, field: "price", sent: body.price, now: card.price });
      }
      if ("condition" in body && conditionCode(card.condition) !== body.condition) {
        bad.push({ sku, field: "condition", sent: body.condition, now: card.condition });
      }
      if ("variant" in body && String(card.variant).toLowerCase() !== body.variant.toLowerCase()) {
        bad.push({ sku, field: "variant", sent: body.variant, now: card.variant });
      }
      if ("title" in body && card.title !== body.title) {
        bad.push({ sku, field: "title", sent: body.title, now: card.title });
      }
    }
    return bad;
  }

  /** Lenient read of /automatic-inventory/row-sync-status: { id: status }. */
  function syncStatuses(resp) {
    const out = {};
    const walk = (n) => {
      if (Array.isArray(n)) return n.forEach(walk);
      if (n && typeof n === "object") {
        const id = n.cardId || n.inventoryId || n.id;
        const st = n.syncStatus || n.status || n.state;
        if (id && typeof st === "string") out[id] = st;
        else Object.entries(n).forEach(([k, v]) => {
          if (typeof v === "string" && /sync|pend|fail|error/i.test(v)) out[k] = v;
          else walk(v);
        });
      }
    };
    walk(resp);
    return out;
  }

  const api = { CONDITION_NAMES, YGO_MIN_PRICE, cards, gameOfTcg, conditionCode, swapCondition,
                swapVariant, tcgplayerSku, changeFiles, plan, overview, receipt, jobsIn, allJobs, requests, verify, syncStatuses,
                record, placement, placementSettings, placementTargets, withPreview, placementResult, some };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.CCPush = api;
})(typeof self !== "undefined" ? self : this);
