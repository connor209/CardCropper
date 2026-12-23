# Testing phase — checklist

Work through this on real batches, in roughly the order a day runs. Tick what
works; for anything that does not, note **what you did, what you expected,
what happened**, and send a screenshot. If the window freezes, also send the
newest file from **Help → Freeze reports…** — it names the exact line.

Before starting: update to the latest build (status bar → Check for updates),
and reload the Chrome extension (`chrome://extensions` → reload).

## 0. Start-up and the window
- [ ] The app opens on the page you used last; Home shows **Today**.
- [ ] Hover a few controls on different pages — every one explains itself.
- [ ] F1 opens/closes a page's guide; Ctrl+1…9 move between pages.
- [ ] Status bar: build, graded count, Comp Finder login all look right.
- [ ] Leave it open 10+ minutes on Home, Market and Batches — no freeze.

## 1. Scan
- [ ] **Scan folders**: make tomorrow's folders; numbering carries on.
- [ ] **Split into stacks** on a real long run: breaks, move a break, file, Undo.
- [ ] **Crop cards** on a real folder: pairing, a swap, crop, outputs look right.

## 2. Batches page
- [ ] Set the Batches folder to where your batches really live.
- [ ] Every batch you expect is listed, fetched ones too; the columns match reality.
- [ ] The blue button does the selected batch's next step, with the right file loaded.
- [ ] Tick three: Grade, Price and Write change file each take all three.
- [ ] Apply a change file: the extension (0.1.9) saves a receipt; Collect from Downloads here turns Pushed to ✓.
- [ ] List a batch, Fetch again: Listed goes up, and the batch moves to Done.
- [ ] A batch the other person is grading is under Someone else's, with their name.
- [ ] Make batches on both computers in turn: no code comes up twice.
- [ ] Refresh on a big folder is quick (seconds, not a hang).

## 3. CardUploader jobs
- [ ] Extension panel shows **Copy token for CardCropper**; it copies.
- [ ] Tools → CardUploader jobs → paste → **List my jobs** shows your jobs.
- [ ] **Fetch job data** saves `job-<batch>.json` beside the right manifest.
- [ ] On Previous Batches, the extension (0.1.10) lists every batch not marked listed, the same number the page shows: tick three, **Save job data**, then **Collect from Downloads** files all three.
- [ ] Save job data from the extension, then **Collect from Downloads** files it.
- [ ] An expired token gives a clear message, not a crash.
- [ ] **CardUploader page** (List & price): every fetched job is in the Job
      list; the table matches what CardUploader shows; grade, house price
      and Δ are filled where you have them; the filters and Find work.
- [ ] Pick a card: your scan and the catalogue picture load; Sold prices /
      Card lookup / eBay ↗ go to the right card.
- [ ] **Grade by eye…** on a fetched job: pictures load (does CardUploader give a
      back image?), keys 1-6 save and move on, zoom, undo, regrade; the Graded
      column and box update.
- [ ] **Several batches ▾**: Grade by eye… runs across the batches you tick; Write one file to push them all… names `push-together.json`.
- [ ] Open a batch from a different place (e.g. copy a batch folder
      elsewhere): its scans still show.

## 3b. Price batches
- [ ] Pick a fetched job; every card is listed with CardUploader's price.
- [ ] **£ Price batch**: answers land six at a time; statuses Ready / Check first / Lookup failed look right.
- [ ] Select a Check first card: the sales are listed with why; double-click one to untick it — the figure changes; Use this price.
- [ ] Type a price, price the batch again (More ▾): your price stays.
- [ ] ＋ Rule for this card…: saved, the card is priced again, the left-out sales say "your rule".
- [ ] 👍 / 👎 say they were kept.
- [ ] Selected ▾ edits only the selected rows on screen.
- [ ] Two copies of a card, one graded NM and one HP: each is priced on its own.
- [ ] The same card in two batches opened together: one to price and check, the
      other "Another copy", and both change files have the price.
- [ ] A card on HOLD shows On HOLD, and the change file's summary names it as not sent.
- [ ] NM at £15+: Home counts it; Show → NM £15+, Selected → Checked in hand clears it.
- [ ] Open a batch graded on the other computer: it warns before opening.
- [ ] Write change file: only Ready / Checked prices go; held cards are named. Apply with the extension.

- [ ] CardUploader jobs…: select several jobs, Fetch job data once — all are saved.
- [ ] **Open several…**: two or three small batches in one list with a Batch column; one £ Price batch does them all.
- [ ] Grade by eye… from there runs from one batch into the next; Ctrl+Z goes back over the join.
- [ ] Grade a card while pricing runs: it is priced again at the new condition afterwards.
- [ ] Write change file, then pick `push-together.json` in the extension (0.1.8 — reload it): totals at the top, a box per batch, a line per card; untick a batch and Apply leaves it out. **First time: small batches, and check them in CardUploader before a big run.**

- [ ] After Apply, **Add to automatic inventory…** (extension 0.1.11): the cards on HOLD are named and not in the count; the total looks right. **First time: one small batch, and check Automatic Inventory and eBay before doing several.**
- [ ] A batch with every card listed shows as listed on Previous Batches; one with a HOLD card does not.

## 3c. Stream labels
- [ ] Pick a graded job: every graded card is listed; HOLD cards say so; the preview looks like the labels you print now.
- [ ] Vintage NM shows LP; Include cards not graded adds the rest, marked.
- [ ] Tick Print LP and MP as LP/MP: LP and MP cards show LP/MP, NM stays NM; the badge fits on the printed label. Untick: back to LP and MP.
- [ ] Right-click one card → Condition → LP/MP: just that card shows LP/MP, and Undo my edits puts it back.
- [ ] Right-click an HP card → Flaws → creased: the Flaws column says creased and the preview has "(creased)" above the badge. Print it: readable, clear of the number line and the badge.
- [ ] Select three cards → Flaws → holo scratch: all three get it, each keeps its other flaws; tick it again and it comes off all three.
- [ ] Edit label… → Flaws → Add ▾ → indent, then type a flaw of your own: both print. Make labels again — still there.
- [ ] Double-click a card, fix the language or set code; Make labels again — the fix is still there.
- [ ] Select a few cards → Make N labels (selected) prints only those.
- [ ] Set quantity… 100 on an ungraded card after Edit label… → Condition NM: it shows "set by hand", the button counts 100 more, the PDF has 100 pages of it.
- [ ] The PDF prints at actual size on the label printer, one label per page, nothing cut off.

## 3d. Live sales
- [ ] Label printer lists the Zretti and picks it; **Test print** prints one
      label, the right size, nothing cut off (else try the paper / Rotate ticks).
- [ ] **Rehearsal…** → Yes: your unshipped orders come in one every 3 s, each
      label says TEST, a buyer with two orders gets REPEAT on the second, End
      rehearsal writes a packing list that matches the Pack page's piles.
- [ ] Typed sales with no eBay: bob, amy, bob → A1, A2, A1 REPEAT · 2nd.
- [ ] Signed in to Comp Finder: **▶ Start show** says "Watching eBay · checked
      Ns ago" and the seconds count up.
- [ ] A real stream sale prints within ~15 s: slot, buyer, card, NEW BUYER.
- [ ] The same buyer again: same slot, REPEAT · 2nd, orange, different sound.
- [ ] An ordinary (non-stream) order during the show → **Not a stream sale**
      frees its slot.
- [ ] **Type a sale** prints at once; the eBay order for it later does NOT print a
      second label (Label column: "matched typed #…").
- [ ] Close CardCropper mid-show and reopen: same show, **Resume watching**, no
      labels printed twice.
- [ ] **■ End show…** writes the packing list; the slots are empty again.
- [ ] How long from hammer to label? (Note it — it decides the check interval.)

## 4. Condition a CSV
- [ ] Prepare a real export; ranking looks sensible (worst first).
- [ ] Grade in the side panel with keys 1-6 and Enter; the review sheet updates.
- [ ] Ctrl+Z undoes the last save and goes back to the card.
- [ ] A note mentioning a crease on an LP is refused, with the reason.
- [ ] **Open prepared batch…** / Recent reopen an earlier batch.
- [ ] **Check against catalogue…**: do the MISMATCH cards really not match? Are
      any real mismatches missed? (This tunes the image thresholds.)

## 5. Grade tab and the Grade library
- [ ] Grade a manifest batch; each grade appears in the Grade library with
      its images.
- [ ] Ctrl+Z on the Grade tab takes back the last grade.
- [ ] Library advice ("graded cards with these counts…") appears after a few
      dozen grades and seems sensible.
- [ ] Promote a few cards to the golden set; `golden/pokemon-en.csv` updated.
- [ ] Once 10+ golden (3 borderline): Blind checks → Start, grade, Score.

## 6. Variants and Card lookup
- [ ] Variants on a real job: catalogue images load, decisions save.
- [ ] Card lookup: English (with and without set), Japanese (`sv4a 056`,
      `… Japanese`), Yu-Gi-Oh (`LOB-EN005`).
- [ ] When pokemontcg.io errors, results still come (from TCGdex).
- [ ] Cardmarket line: does **exact** match what Cardmarket's site shows for
      that print? Check 5 cards, including a 1st Edition / reverse / alt art.

## 6b. Live lookup
- [ ] Live lookup → API key… saves; the line under the buttons says Ready.
- [ ] Open overlay: the frame's middle is see-through and clicks reach the stream.
- [ ] Drag by the top bar, resize from ◢; close and reopen — it comes back where it was.
- [ ] On a real stream: a card held still is read once (not again while held);
      the next card is read; waving hands trigger nothing.
- [ ] The panel's card and price are right; a two-printing card says "Comes as…".
- [ ] A graded slab shows company, grade and cert.
- [ ] On a 125%/150% scaled display the captured picture (small one in the panel)
      is what is inside the frame, not offset.
- [ ] The page lists every card; eBay sold / Card lookup / UK sold prices go to it.
- [ ] Resting the pointer on a row pops out the captured card beside the pick.
- [ ] Note how many seconds a first-time card takes, and a repeated one.
- [ ] The outline follows a card moved about (yellow) and turns green when it is held.
- [ ] Untick Find card edges: no outline; cards are still read when the picture holds still.
- [ ] The page's top line says "Picture index: 20,… cards" once the overlay has opened,
      and (after the first open has downloaded the card numbers) "Picture model: 20,… cards".
- [ ] Show a card, another, then the first again: the third read is instant, "Shown earlier
      at …", with any modifier pressed the first time. ⟳ reads it afresh.
- [ ] Pictures only (no Claude): cards are matched with no API key needed ("Pictures only:
      matched by picture"); a reprint twin or a close call is marked check.
- [ ] Picture model: a card in a toploader or a hand, with no green outline, still shows its
      closest picture at once — and the right card.
- [ ] A Pikachu (or any name with many printings) answers in a few seconds the first time.
- [ ] Cover the name with a finger: the card is still found ("Found by its picture").
- [ ] A German/French card: found, labelled "· German", eBay link searches German copies.
- [ ] A Japanese card: found in the Japanese catalogue, or the same-art English card marked check.
- [ ] Signed in to Comp Finder: "eBay UK sold: £…" arrives under the prices and in
      the list's eBay UK sold column. Signed out: it says to sign in, nothing else breaks.
- [ ] Hold a Pokémon card still: its closest picture shows at once ("Reading the card to
      confirm…"), then the confirmed result. Review… shows the steps' times — send them.
- [ ] After marking a stream's reads in Review…, try Trust clear picture matches: are the
      ones it takes without reading right?
- [ ] Modifier buttons under a read card: press Reverse Holo — "Looking it up again…",
      then the reverse holo price, the eBay link and the UK sold price for a reverse holo.
      Stamped adds "Stamped" to the searches. Press again to undo. Modifiers… edits the list.
- [ ] £ on the overlay's bar: the purple sale box. Lay it over the auction panel; its
      bar follows the lot ("Sale · #007 · £7.00 · 0:03"). When the lot ends the price
      appears in the Sold for column against the card read for it, and in Sales file.
      Tell me what the panel shows the moment a lot sells, and any price it got wrong.
- [ ] Leave it on a stream for ~10 minutes, then Review…: every read is there with
      the captured card beside the pick; 1/2 mark and move on; the score line adds up.
- [ ] Send me the day's live-snapshots folder (with your marks) to tune it.

## 7. Market
- [ ] Search sold for 5 cards you know well; do the suggested prices agree
      with your judgement?
- [ ] Language: English only vs All languages on a Japanese card.
- [ ] Leave out / Count it anyway / Reset what-if behave.
- [ ] Use this price… then Batch & price uses it ("your price").
- [ ] ☆ Watch two cards; Check prices now; change shows.
- [ ] Pictures: do any listing photos appear? (Expected: often not — eBay
      blocks; tell me if never.)
- [ ] Several searches in a row, then idle — no freeze.

## 8. Batch & price → Terapeak → change file
- [ ] Price & report a real job (try Count every language once).
- [ ] **See sales in Market** opens it card by card.
- [ ] Terapeak checks lists the job's checks; Open Terapeak is already searched.
- [ ] Save prices / Keep current; the CSV is right; **Report again** runs.
- [ ] Write change file; apply with the extension on a test batch; diff is right.

## 9. Housekeeping
- [ ] File → Back up settings… makes a zip; `backups/` gets a weekly one.
- [ ] Today list is accurate after a day's work.

## Known gaps (not bugs)
- Japanese sets TCGdex lists without cards (e.g. Eevee Heroes) can't be found.
- Yu-Gi-Oh prints sharing a name show a Cardmarket price **range**.
- Image-matching thresholds are tuned on simulated scans only.
- Listing photos depend on eBay letting the app see the page.
