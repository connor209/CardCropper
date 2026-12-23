# CardCropper for CardUploader (Chrome extension)

Pushes CardCropper's results (prices, conditions, variant switches) into your
own CardUploader batches, from your own logged-in tab, after you have seen a
diff and clicked **Apply**.

**Unofficial.** CardUploader has no public API or bulk import. This uses the
JSON backend the CardUploader web app itself calls (read from the app's code,
21 Nov 2026). It can change without notice, so check CardUploader's terms
before relying on it. Every call is made with your session, from the
CardUploader page, exactly as the batch page would make it.

## Install

1. Chrome → `chrome://extensions` → turn on **Developer mode**.
2. **Load unpacked** → pick this `extension` folder.
3. Open a batch on carduploader.com and click the CardCropper toolbar button.

## Use

- **Save job data** writes `job-<batch>.json` (`GET /jobs/{id}/data`). CardCropper's
  Variants tab, `--cli price` and `--cli changes` read it.
- **Save several batches** lists your batches (it opens by itself on a page that
  is not one batch, such as Previous Batches), less those marked listed. Tick the ones you want
  (Shift-click for a run; Find takes several, `PD, PJ, OM`) and **Save job data**
  reads them one at a time into one `carduploader-jobs-….json`. CardCropper's
  **Collect from Downloads** (in its CardUploader jobs window) files each beside
  its batch. One that could not be read is named and stays ticked. Read-only.
- **Save batch history** writes `carduploader-history.json` (`GET /jobs/history/view`,
  every page, counted against CardUploader's total).
  `--cli batch --history` reads it so a batch code is never reused.
- **Copy token for CardCropper** copies this tab's session (CardUploader's
  sign-in cookie, which only the extension can read — hence the `cookies`
  permission), for CardCropper's **CardUploader jobs** window (Tools menu),
  which lists your jobs and fetches a job's data straight into its batch
  folder — read-only. It works until you sign out of CardUploader; CardCropper
  keeps it in memory only. (Or leave the saved JSON in Downloads:
  CardCropper's **Collect from Downloads** files it.) After updating the
  extension, press its reload button in `chrome://extensions` and reload the
  CardUploader tab.
- **Apply a change file** (`changes-<batch>.json` from CardCropper):
  1. The job is read fresh, and each change is checked against it. A change
     whose old value no longer matches CardUploader, an unknown SKU, a
     Yu-Gi-Oh price under £1.99, or a title the variant words cannot be found
     in is **refused** and listed — never sent.
  2. What will change is shown: totals at the top (batches, cards, prices,
     conditions, variants, live on eBay, not sent), then each batch with a
     line per card, old → new, and the new title where it changes. Cards
     **live on eBay** are shown apart: edits to them push to eBay, and a
     variant switch ends, creates or merges eBay listings. Untick a batch to
     leave it out.
  3. **Apply** sends `POST /inventory/batch` three cards at a time, about one
     request a second, `_delta: true` (only the fields sent change), and
     **stops at the first error**.
  4. For listed cards it waits on `POST /automatic-inventory/row-sync-status`
     for "Synced" (about 30-60 s), then re-reads the job and reports every
     field that does not read back as sent. Each batch shows where it has
     got to; the full log is at the bottom of the panel.
  5. It saves `carduploader-jobs-pushed-….json` to Downloads: each batch as it
     now is, and a receipt (what was sent, whether it read back). CardCropper's
     Batches page files it with **Collect from Downloads**. **Save receipt
     again** is there in case Chrome blocked the download.

**Several batches at once.** Pick several change files, or CardCropper's
`push-together.json` (Price batches writes it when several batches are open).
Every batch is read and shown in one diff, then **Apply** takes them one at a
time. Each after the first is read again before it is sent, and not sent if it
no longer matches its diff. An error, or a card that does not read back as
sent, ends the run: the batches after it are not begun, and are named. Picking
the file again carries on — cards already done are refused as already changed.

**Add to automatic inventory.** After Apply, or for batches ticked in the
batch list, **Add to automatic inventory…** does what CardUploader's Add to
inventory does for eBay fixed price, several batches in one go:
1. Each batch is read, and CardUploader's own preview
   (`POST /inventory/platforms/preview`) says what would happen. Nothing is
   sent yet.
2. The review shows each batch's cards and total. Cards on **HOLD** in
   CardCropper, sold, already listed, with no price, or already linked to an
   eBay listing are never sent. Cards CardCropper held back for another reason
   (not graded, not priced, Check first) go only if you tick them.
3. HOLD comes from the batch's change file, kept in this browser when you pick
   it. A batch without one, or whose prices, conditions or variants are not as
   the change file has them, starts unticked and says why. A HOLD set after the
   change file was written is not known: write and pick it again.
4. **Combine identical cards**, and the price from which a card gets its own
   listing, start as you last chose them on CardUploader.
5. **Add**, then **Yes**, sends `POST /inventory/platforms` one batch at a time,
   each read again first and not sent if it has changed. With **Go live on
   add** on, that lists them on eBay at once. Anything unexpected stops the
   run and is never sent again: look in Automatic Inventory first.
6. A batch is marked listed (`POST /listings/mark-listed`) only once every
   unsold card in it is listed, because that mark lists every card in the
   batch. The batches as they now are go to Downloads for **Collect from
   Downloads**.

Only eBay is added; other platforms are left as they are.

Only the SKUs in the change file are touched. A condition or variant change
carries the TCGplayer SKU for the new variant × condition (from the card's
`skus[]`) and the current title with only the variant words and/or the
trailing condition code swapped — titles are never rebuilt from scratch.

## Testing a change to the payloads

`node extension/test/push.test.js` checks the request bodies against the ones
captured from the batch page. To capture a new one without touching the
server: in a logged-in CardUploader tab, wrap `window.fetch` so non-GET
requests are logged and answered with a fake error, make the edit in the UI,
read the log, then close the tab and choose "Leave".
