// node extension/test/push.test.js — the payloads the push module builds.
"use strict";
const assert = require("assert");
const P = require("../lib/push.js");

const skus = (variants) => variants.flatMap((v, i) =>
  Object.values(P.CONDITION_NAMES).map((c, j) => ({ sku: 1000 + i * 10 + j, variant: v, condition: c })));
const job = {
  settings: { tcg: "mtg" },
  results: { cards: [
    { inventoryId: "inv-1", sku: "MTG-I1", status: "processed", price: "", condition: "LP",
      variant: "Normal", title: "Divine Transformation Uncommon Fourth Edition Magic: The Gathering LP",
      skus: skus(["Normal", "Foil"]) },
    { inventoryId: "inv-54", sku: "KH54", status: "listed", price: "3.49", condition: "NM",
      variant: "1st Edition", title: "Growlithe DPBP#063 Shining Darkness Pokemon Japanese 1st Edition NM",
      skus: skus(["1st Edition", "Unlimited"]) },
    { inventoryId: "inv-7", sku: "KA7", status: "processed", price: "2.49", condition: "NM",
      variant: "Normal", title: "Lugia 78/124 Fates Collide Pokemon NM",
      skus: skus(["Normal", "Reverse Holofoil"]) },
    { inventoryId: "inv-9", sku: "KA9", status: "processed", price: "2.49", condition: "NM",
      variant: "Holofoil", title: "Weird Title NM", skus: skus(["Holofoil", "Reverse Holofoil"]) }
  ] }
};
const file = (changes, game = "mtg") => ({ kind: "cardcropper-changes", jobId: "j", game, changes });

// Price, as captured: {"inventoryId","_delta":true,"price":"0.99"}
let p = P.plan(file([{ sku: "MTG-I1", field: "price", value: "0.99", old: "" }]), job);
assert.deepStrictEqual(p.items[0].body, { inventoryId: "inv-1", _delta: true, price: "0.99" });
const reqs = P.requests("j", p.tcg, p.items);
assert.deepStrictEqual(reqs[0], { jobId: "j", jobType: "ungraded", tcg: "mtg",
  cards: [p.items[0].body], photoEditMarks: true });

// Condition, as captured on MTG-I1 LP -> MP: title's last word and the SKU for the new condition.
p = P.plan(file([{ sku: "MTG-I1", field: "condition", value: "MP", old: "LP" }]), job);
assert.deepStrictEqual(p.items[0].body, { inventoryId: "inv-1", _delta: true, condition: "MP",
  wasOptimized: false, tcgplayer_sku: 1002,
  title: "Divine Transformation Uncommon Fourth Edition Magic: The Gathering MP" });

// Variant, as captured on KH54 1st Edition -> Unlimited.
p = P.plan(file([{ sku: "KH54", field: "variant", value: "Unlimited", old: "1st Edition" }], "pokemon"), job);
assert.deepStrictEqual(p.items[0].body, { inventoryId: "inv-54", _delta: true, variant: "Unlimited",
  variants: ["Unlimited"], tcgplayer_sku: 1010,
  title: "Growlithe DPBP#063 Shining Darkness Pokemon Japanese Unlimited NM" });
assert.ok(p.items[0].listed, "a listed card is flagged");

// Normal -> Reverse Holofoil inserts the words before the condition; with a condition change too.
p = P.plan(file([{ sku: "KA7", field: "variant", value: "Reverse Holofoil", old: "Normal" },
                 { sku: "KA7", field: "condition", value: "LP", old: "NM" },
                 { sku: "KA7", field: "price", value: "4.49", old: "2.49" }], "pokemon"), job);
assert.strictEqual(p.items.length, 1);
assert.strictEqual(p.items[0].body.title, "Lugia 78/124 Fates Collide Pokemon Reverse Holofoil LP");
assert.strictEqual(p.items[0].body.tcgplayer_sku, 1011);
assert.strictEqual(p.items[0].body.price, "4.49");

// Refusals: unknown SKU, stale old value, YGO under £1.99, title without the variant words.
p = P.plan(file([{ sku: "NOPE", field: "price", value: "1" },
                 { sku: "KA7", field: "price", value: "4.49", old: "9.99" },
                 { sku: "KA9", field: "variant", value: "Reverse Holofoil", old: "Holofoil" }], "pokemon"), job);
assert.strictEqual(p.items.length, 0);
assert.strictEqual(p.refused.length, 3);
p = P.plan(file([{ sku: "MTG-I1", field: "price", value: "0.99" }], "yugioh"), job);
assert.ok(p.refused[0].reason.includes("below"), "Yu-Gi-Oh floor");
assert.throws(() => P.plan({ changes: [] }, job), /not a CardCropper change file/);

// Verify against a re-read.
p = P.plan(file([{ sku: "MTG-I1", field: "price", value: "0.99" }]), job);
assert.deepStrictEqual(P.verify(p.items, job), [{ sku: "MTG-I1", field: "price", sent: "0.99", now: "" }]);
const after = JSON.parse(JSON.stringify(job));
after.results.cards[0].price = "0.99";
assert.deepStrictEqual(P.verify(p.items, after), []);

assert.deepStrictEqual(P.syncStatuses({ statuses: [{ cardId: "a", syncStatus: "Synced" }] }), { a: "Synced" });
assert.deepStrictEqual(P.syncStatuses({ a: "Pending", b: "Synced" }), { a: "Pending", b: "Synced" });

// Several change files: loose, or as CardCropper's one file; never one job twice.
const cf = (id) => ({ kind: "cardcropper-changes", jobId: id, jobName: `N${id}`, changes: [] });
const set = (...files) => ({ kind: "cardcropper-changes-set", files });
assert.deepStrictEqual(P.changeFiles([set(cf("1"), cf("2")), cf("3")]).map((f) => f.jobId), ["1", "2", "3"]);
assert.strictEqual(P.changeFiles([cf("")]).length, 1, "a lone file may leave its job to the panel");
assert.throws(() => P.changeFiles([cf("1"), cf("")]), /no jobId/);
assert.throws(() => P.changeFiles([set(cf("1")), cf("1")]), /twice/);
assert.throws(() => P.changeFiles([cf("1"), { hello: 1 }]), /not a CardCropper change file/);
assert.throws(() => P.changeFiles([set()]), /no change files/);

// What the panel shows: one entry per card, only real differences, counts to match.
p = P.plan(file([{ sku: "KA7", field: "condition", value: "LP", old: "NM" },
                 { sku: "KA7", field: "price", value: "4.49", old: "2.49" },
                 { sku: "NOPE", field: "price", value: "1" }, { sku: "NOPE", field: "condition", value: "LP" }], "pokemon"), job);
let o = P.overview(p);
assert.strictEqual(o.cards.length, 1);
assert.deepStrictEqual([o.cards[0].price, o.cards[0].condition.value, o.cards[0].variant], [{ old: "2.49", value: "4.49" }, "LP", undefined]);
assert.ok(/ LP$/.test(o.cards[0].newTitle) && / NM$/.test(o.cards[0].title));
assert.deepStrictEqual([o.n.cards, o.n.price, o.n.condition, o.n.variant, o.n.refused, o.n.same], [1, 1, 1, 0, 1, 0]);
assert.strictEqual(o.n.value.toFixed(2), "2.00");
p.rows.find((r) => r.field === "price").old = "";
assert.strictEqual(P.overview(p).n.value, 0, "a first price is not a rise");
o = P.overview(P.plan(file([{ sku: "KA7", field: "price", value: "2.49" }], "pokemon"), job));
assert.deepStrictEqual([o.n.cards, o.n.price, o.n.same], [1, 0, 1], "a price it already has is no change");

// The batch list: newest first, once each, and a job's cards are not batches.
assert.deepStrictEqual(P.jobsIn({ data: { jobs: [
  { jobId: "a", jobName: "PD", cardCount: 50, createdAt: "2026-12-20T10:00:00Z", cards: [{ id: "c1", name: "Lugia" }] },
  { id: "b", name: "PJ", cards: [{ id: "c2", name: "Natu" }], createdAt: "2026-12-21T10:00:00Z" },
  { id: "b", name: "PJ" }, { id: "x" }] } }).map((j) => [j.id, j.name, j.cards]), [["b", "PJ", 1], ["a", "PD", 50]]);
assert.deepStrictEqual(P.jobsIn({ success: true }), []);

// The receipt CardCropper's Batches page reads.
const rb = { id: "j", name: "PD", change: { created: "2026-12-23T10:00:00" },
             plan: P.plan(file([{ sku: "KA7", field: "price", value: "4.49", old: "2.49" }, { sku: "NOPE", field: "price", value: "1" }], "pokemon"), job) };
const rc = P.receipt(rb, { sent: 1, ok: true, synced: false, why: "" });
assert.deepStrictEqual([rc.jobName, rc.changesCreated, rc.sent, rc.of, rc.refused, rc.ok, rc.synced],
                       ["PD", "2026-12-23T10:00:00", 1, 1, 1, true, false]);

// Adding to Automatic Inventory: what is held back, what is asked, what CardUploader said.
{
  const c = (sku, more) => ({ sku, inventoryId: `i-${sku}`, title: `${sku} NM`, price: "2.49", condition: "NM", variant: "Normal", status: "processed", ...more });
  const batch = { results: { cards: [c("A1"), c("A2"), c("A3"), c("A4", { status: "sold" }), c("A5", { status: "listed" }), c("A6", { price: "" }), c("A7", { inventoryId: null }), c("A8")] } };
  const ch = { jobId: "j", created: "2026-12-23T10:00:00", changes: [{ sku: "A1", field: "price", value: "2.49" }], inHand: ["A1", "A2"],
               leftOut: [{ sku: "A2", why: "HOLD", hold: true }, { sku: "A3", why: "Check first", hold: false }] };
  assert.strictEqual(P.record({ jobId: "j", changes: [] }), null, "an older file says nothing of HOLD");
  const rec = P.record(ch);
  let pl = P.placement(batch, rec);
  assert.deepStrictEqual(pl.cards.map((x) => [x.sku, x.state]), [["A1", "in"], ["A2", "out"], ["A3", "ask"], ["A4", "out"], ["A5", "out"], ["A6", "out"], ["A7", "out"], ["A8", "in"]]);
  assert.deepStrictEqual([pl.cards[1].why, pl.notes, pl.inHand], ["on HOLD", [], ["A1"]]);
  assert.match(P.placement(batch, null).notes[0], /cannot tell which cards are on HOLD/);
  ch.changes[0].value = "9.99";
  assert.match(P.placement(batch, P.record(ch)).notes[0], /A1. Apply the change file first/);

  const said = { preview: [{ platform: "manapool", cards: [{ id: "i-A8", action: "enroll" }] },
                           { platform: "ebay", cards: [{ id: "i-A1", action: "enroll", shape: "combined" }, { id: "i-A3", action: "skip", reason: "ebay_item_linked" }, { id: "i-A2", action: "enroll" }] }] };
  const after = P.withPreview(pl.cards, said);
  assert.deepStrictEqual(after.filter((x) => x.state !== "out").map((x) => [x.sku, x.combined]), [["A1", true]]);
  assert.match(after[2].why, /linked to an eBay listing/);
  assert.match(after[7].why, /does not mention/);
  assert.throws(() => P.withPreview(pl.cards, {}), /not in the form/);

  assert.deepStrictEqual(P.placementTargets(true, 20), { ebay: { state: "automatic", source: "ebay_automatic", combineThreshold: 20 } });
  assert.deepStrictEqual(P.placementTargets(false, 20), { ebay: { state: "automatic", source: "ebay_automatic", independentListings: true } });
  const last = { ebay: { state: "automatic", source: "ebay_automatic", combineThreshold: 15 } };
  assert.deepStrictEqual(P.placementSettings({ settings: { automaticGoLiveOnAdd: true, addToInventoryLastPlatforms: last } }), { goLive: true, remembered: true, combine: true, threshold: 15 });
  assert.strictEqual(P.placementSettings({ automaticGoLiveOnAdd: false }).goLive, false);
  assert.throws(() => P.placementSettings({}), /could not read/);
  assert.throws(() => P.placementSettings({ automaticEbayInventory: false }), /is off/);

  const r = P.placementResult({ results: [{ platform: "ebay", groups: { waiting: 3, notLive: 1 }, rejected: [{ reason: "no_title" }] }] }, 5);
  assert.deepStrictEqual([r.added, r.notLive, r.refused, r.login], [4, 1, { "it has no title": 1 }, false]);
  assert.throws(() => P.placementResult({}, 5), /did not say/);
}

// Every page of the batch list, or an error: never a short list.
(async () => {
  const all = Array.from({ length: 120 }, (_, i) => ({ jobId: `h${i}`, id: `h${i}`, jobName: i === 3 ? null : `J${i}`, listed: i % 2 === 0,
    createdAt: "2026-12-21T10:00:00Z", settings: { sku_prefix: `P${i}` }, results: { totalCards: 50 } }));
  const pages = (of, asked = []) => async (path) => {
    const p = Number(/&page=(\d+)$/.exec(path)[1]);
    asked.push(p);
    return { jobs: all.slice((p - 1) * 50, p * 50), totals: { batches: of } };
  };
  const asked = [];
  const got = await P.allJobs(pages(120, asked));
  assert.deepStrictEqual([got.jobs.length, got.complete, asked], [120, true, [1, 2, 3]]);
  const list = P.jobsIn(got);
  assert.deepStrictEqual([list.length, list[0].cards, list[0].listed, list[1].listed, list[3].name], [120, 50, true, false, "P3"]);
  await assert.rejects(P.allJobs(pages(121)), /120 of 121/);
  await assert.rejects(P.allJobs(async () => [{ jobId: "x" }]), /not in the form/);
  await assert.rejects(P.allJobs(async () => ({ jobs: [] })), /0 of \?/);
  console.log("extension push: ok");
})().catch((e) => { console.error(e); process.exit(1); });
