"""
Talking to Comp Finder's pricing engine for the Price batches page.

Comp Finder decides which sales are the card — the sale filter, the depth-3
search ladder (exact, no set, no printing words, unpadded number, numerator
only, set code, no language word), the language and lot rules and YOUR rules
for a card — and works the house price and the decision. This module only
asks it and hands back what it said. Nothing here decides whether a sale
counts: that lives in Comp Finder once, so a rule fixed there is fixed here.

Four calls, all with the Comp Finder session the app already keeps
(`compfinder_auth`, the same one Market and Batch & price use):

* `price_cards`   POST /api/batch-comps, fields form, depth 3 — a few cards a
                  call, one call after another (SoldComps allows 60 searches a
                  minute and a depth-3 card runs ~7).
* `reprice`       POST /api/batch-comps {reprice} — the house price over sales
                  you picked. No search; nothing spent.
* `list_rules` / `save_rule`   GET / POST /api/price-rules.
* `vote`          POST /api/price-feedback — 👍 / 👎 on a price.

Every function takes `post`/`get` so the tests run without a network.
"""

import json
import urllib.error
import urllib.request

from . import pricing

#: Cards per pricing call. Add copies sends six: at depth 3 that is ~42
#: searches, inside a minute of SoldComps' allowance and Vercel's 300s.
PER_CALL = 6


class NotSignedIn(pricing.CompFinderError):
    """Comp Finder refused the session."""


def base_url():
    return pricing.COMP_FINDER


def _cookie():
    try:
        from . import compfinder_auth
        compfinder_auth.ensure_fresh()
    except Exception:                                      # noqa: BLE001 — a pasted cookie still works
        pass
    cookie = pricing.comp_finder_cookie()
    if not cookie:
        raise NotSignedIn("Not signed in to Comp Finder — use More → Comp Finder sign-in… "
                          "on the Market page (or the status bar).")
    return cookie


def _request(method, path, body=None, timeout=320):
    url = base_url() + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json",
                                          "Accept": "application/json",
                                          "Cookie": _cookie()})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            res = json.loads(e.read().decode("utf-8"))
        except ValueError:
            raise pricing.CompFinderError(f"Comp Finder: HTTP {e.code}") from None
        if e.code == 401 or res.get("isAuthError") and "Not signed in" in str(res.get("error")):
            raise NotSignedIn(res.get("error") or "Not signed in.") from None
        return res


def http_post(path, body):
    return _request("POST", path, body)


def http_get(path, timeout=320):
    return _request("GET", path, timeout=timeout)


def price_cards(cards, depth=3, fresh=False, per_call=PER_CALL, post=None, progress=None,
                stop=None):
    """
    House prices for `cards` (fields-form dicts, see house_batch.card_for_row),
    `per_call` at a time. Returns {sku: result}. A call that fails outright
    marks its cards with an `error` result rather than losing the batch,
    except a refused login or SoldComps key, which ends it (there is nothing
    to carry on to). `stop()` returning True ends it between calls.
    """
    post = post or http_post
    out = {}
    for i in range(0, len(cards), per_call):
        if stop and stop():
            break
        chunk = cards[i:i + per_call]
        body = {"cards": chunk, "depth": depth}
        if fresh:
            body["fresh"] = True
        try:
            res = post("/api/batch-comps", body)
        except NotSignedIn:
            raise
        except (pricing.CompFinderError, OSError, ValueError) as exc:
            res = {"ok": False, "error": str(exc), "results": []}
        results = res.get("results") or []
        if not results:
            err = res.get("error") or "Comp Finder gave no answer"
            if res.get("isAuthError"):
                raise pricing.CompFinderError(err)
            for c in chunk:
                out[c["sku"]] = {"sku": c["sku"], "error": err, "decision": "hold",
                                 "decision_reason": "comp lookup failed — run it again"}
        else:
            for c, r in zip(chunk, results):
                out[c["sku"]] = r
        if progress:
            progress(min(i + per_call, len(cards)), len(cards))
        if res.get("ok") is False and results and res.get("error"):
            # A refused key or spent quota mid-call: the route says so once.
            raise pricing.CompFinderError(res["error"])
    return out


def reprice(items, post=None):
    """{id: answer} for [{id, sales: [{price, postage}], condition, game}]."""
    post = post or http_post
    res = post("/api/batch-comps", {"reprice": items})
    if not res.get("ok"):
        raise pricing.CompFinderError(res.get("error") or "Comp Finder could not reprice")
    return {r.get("id"): r for r in res.get("results") or []}


def list_rules(get=None):
    """(kinds, {card_key: rule row}, problem). Problem is a sentence or ''."""
    get = get or http_get
    res = get("/api/price-rules")
    kinds = res.get("kinds") or []
    rules = {r["card_key"]: r for r in res.get("rules") or [] if r.get("card_key")}
    problem = "" if res.get("ok") else (res.get("error") or "rules could not be read")
    return kinds, rules, problem


def save_rule(key, label, rule, row=None, post=None):
    """Keep (or, empty, remove) the rule for one card. Returns Comp Finder's answer."""
    post = post or http_post
    body = {"key": key, "label": label, "rule": rule}
    if row is not None:
        body["row"] = row
    return post("/api/price-rules", body)


def vote(verdict, row, reason=None, comment=None, post=None):
    """👍 ("up"), 👎 ("down", needs a reason) or "clear" on one row's price."""
    post = post or http_post
    body = {"verdict": verdict, "row": row, "key": row.get("rule_key")}
    if verdict == "down":
        body["reason"] = reason
    if comment:
        body["comment"] = comment
    return post("/api/price-feedback", body)
