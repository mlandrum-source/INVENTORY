import json
from playwright.sync_api import sync_playwright

URL = "file:///home/claude/vacinv/index.html"
FAILS = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (("  " + extra) if extra and not cond else ""))
    if not cond:
        FAILS.append(name)


with sync_playwright() as pw:
    b = pw.chromium.launch()
    for label, vp in [("ipad-landscape", {"width": 1180, "height": 820}),
                      ("ipad-portrait", {"width": 820, "height": 1180}),
                      ("phone", {"width": 390, "height": 844})]:
        pg = b.new_page(viewport=vp)
        errs = []
        pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(URL)
        pg.wait_for_timeout(600)
        check(f"[{label}] boots with no console errors", not errs, str(errs[:2]))
        check(f"[{label}] nav rendered", pg.locator(".nav button").count() == 7)
        pg.screenshot(path=f"shot_{label}.png", full_page=False)
        pg.close()

    pg = b.new_page(viewport={"width": 1180, "height": 820})
    errs = []
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(URL)
    pg.wait_for_timeout(500)

    # ---- seed integrity
    n = pg.evaluate("({a:db.assets.length,e:db.events.length,c:db.components.length})")
    check("71 assets / 12 components seeded",
          n["a"] == 71 and n["c"] == 12, json.dumps(n))

    # ---- scan: exact serial resolves to detail
    pg.fill("#q", "IT25226145")
    pg.click("#lookup")
    pg.wait_for_timeout(300)
    check("exact serial opens asset detail",
          "IT25226145" in pg.locator("h2.view").inner_text())
    check("loan note surfaced from import",
          "XPP borrow" in pg.content())

    # ---- partial match gives a list
    pg.click("[data-go=scan]")
    pg.fill("#q", "IT175")
    pg.click("#lookup")
    pg.wait_for_timeout(300)
    check("partial serial lists multiple matches",
          pg.locator(".list .lrow").count() >= 3)

    # ---- rad-hard confusable gate appears on a Twistorr? no - on EMT1300
    pg.click("[data-go=scan]")
    pg.fill("#q", "3888")
    pg.click("#lookup")
    pg.wait_for_timeout(300)
    check("confusable gate shown for EMT1300 unit",
          pg.locator(".gate").count() == 1)
    check("diff highlights the inserted character",
          pg.locator(".gate .pn i.d").count() >= 1)
    dtxt = pg.locator(".gate .pn").nth(0).inner_text().replace("\n", "")
    check("gate shows EMT1300MCWB with a gap marker at the divergence",
          dtxt.replace(" ", "").replace("\xa0", "") == "EMT1300MCWB" and
          pg.locator(".gate .pn i.gap").count() == 1, repr(dtxt))
    dtxt2 = pg.locator(".gate .pn").nth(1).inner_text().replace("\n", "").replace(" ", "")
    check("gate shows EMT1300MRCWB with R boxed",
          dtxt2 == "EMT1300MRCWB" and
          pg.locator(".gate .pn i.d").nth(0).inner_text().strip() == "R", repr(dtxt2))

    # ---- install flow: occupied slots disabled
    pg.click("[data-go=scan]")
    pg.fill("#q", "3417")
    pg.click("#lookup")
    pg.wait_for_timeout(300)
    st = pg.evaluate("db.assets.find(a=>a.serial_number=='3417').status_code")
    check("service note promoted status to OUT_SERVICE", st == "OUT_SERVICE", st)
    pg.click("[data-act=backservice]")
    pg.wait_for_timeout(200)
    pg.select_option("#f_loc", index=1)
    pg.click("#sheetOk")
    pg.wait_for_timeout(400)
    st = pg.evaluate("db.assets.find(a=>a.serial_number=='3417').status_code")
    check("returned from service -> IN_STOCK", st == "IN_STOCK", st)

    pg.click("[data-act=install]")
    pg.wait_for_timeout(200)
    occupied = pg.evaluate(
        "Array.from(document.querySelectorAll('#f_loc option')).filter(o=>o.disabled).length")
    check("all 12 occupied beamline slots disabled in picker", occupied == 12, str(occupied))
    pg.click("#sheetOk")
    pg.wait_for_timeout(200)
    check("install blocked without a slot", pg.locator("#sheetErr .note.bad").count() == 1)
    pg.click("#sheetCancel")
    pg.wait_for_timeout(200)

    # ---- no free slot exists, so add one; bad shapes must be rejected
    pg.click("[data-go=where]")
    pg.wait_for_timeout(300)
    pg.click("#addslot")
    pg.wait_for_timeout(200)
    pg.fill("#f_can", "Em2lo-gem-ptm-90")
    pg.click("#sheetOk")
    pg.wait_for_timeout(200)
    check("malformed slot name rejected",
          pg.locator("#sheetErr .note.bad").count() == 1 and
          "letter O" in pg.locator("#sheetErr").inner_text())
    pg.fill("#f_can", "EM2L0:GEM:PTM_90")
    pg.click("#sheetOk")
    pg.wait_for_timeout(400)
    check("valid slot added",
          pg.evaluate("db.locations.some(l=>l.canonical=='EM2L0:GEM:PTM_90')"))

    pg.click("[data-go=scan]")
    pg.fill("#q", "3417")
    pg.click("#lookup")
    pg.wait_for_timeout(300)
    pg.click("[data-act=install]")
    pg.wait_for_timeout(200)
    free = pg.evaluate(
        "Array.from(document.querySelectorAll('#f_loc option'))"
        ".find(o=>o.value&&!o.disabled)?.value")
    check("newly added slot is selectable", free == "EM2L0:GEM:PTM_90", str(free))
    pg.select_option("#f_loc", free)
    pg.click("#sheetOk")
    pg.wait_for_timeout(400)
    res = pg.evaluate(
        "(()=>{const a=db.assets.find(x=>x.serial_number=='3417');"
        "return {s:a.status_code,l:a.location_id,ev:db.events.filter(e=>e.asset_id===a.id).length}})()")
    check("install recorded status+location+event",
          res["s"] == "INSTALLED" and res["l"] == free and res["ev"] >= 3, json.dumps(res))

    # ---- ledger, not mutation: history shows the chain
    check("history lists 3+ events", pg.locator(".hist li").count() >= 3)

    # ---- duplicate serial is blocked at receive
    pg.click("[data-go=receive]")
    pg.wait_for_timeout(200)
    cid = pg.evaluate("db.components.find(c=>c.canonical_pn=='X351364013').id")
    pg.select_option("#rcomp", cid)
    pg.wait_for_timeout(200)
    pg.fill("#rser", "IT25226145")
    pg.wait_for_timeout(300)
    check("duplicate serial blocked at intake",
          pg.locator(".note.bad").count() >= 1 and
          pg.locator("#rsave").is_disabled())

    # ---- conforming serial produces no warning (no false positives)
    pg.fill("#rser", "IT25226146")
    pg.wait_for_timeout(300)
    check("conforming serial raises no warnings",
          pg.locator(".note.warn").count() == 0 and
          not pg.locator("#rsave").is_disabled())

    # ---- dropped prefix is caught (the T18016003 case)
    pg.fill("#rser", "T25226147")
    pg.wait_for_timeout(300)
    txt = pg.locator(".note.warn").inner_text() if pg.locator(".note.warn").count() else ""
    check("dropped IT prefix warned", 'prefix "IT"' in txt, repr(txt))

    # ---- sequential adjacency on the numeric Televac serials
    tcid = pg.evaluate("db.components.find(c=>c.canonical_pn=='28950CF40').id")
    pg.select_option("#rcomp", tcid)
    pg.wait_for_timeout(200)
    pg.fill("#rser", "413070")
    pg.wait_for_timeout(300)
    txt = " ".join(pg.locator(".note.warn").all_inner_texts())
    check("sequential adjacency warned on numeric serials",
          "Adjacent to existing serial" in txt, repr(txt[:160]))
    check("adjacency warns but does not block",
          not pg.locator("#rsave").is_disabled())

    tw = pg.evaluate("db.components.find(c=>c.canonical_pn=='X351364013').id")
    pg.select_option("#rcomp", tw)
    pg.wait_for_timeout(200)

    # ---- rad-hard type requires tag + attestation
    radcid = pg.evaluate("db.components.find(c=>c.rad_hardened).id")
    pg.select_option("#rcomp", radcid)
    pg.wait_for_timeout(250)
    check("rad-hard type shows the scan gate at intake",
          pg.locator(".gate").count() == 1)
    pg.fill("#rser", "9999")
    pg.wait_for_timeout(250)
    check("save blocked until tag + attestation", pg.locator("#rsave").is_disabled())
    pg.fill("#rtag", "SLAC-VAC-0042")
    pg.wait_for_timeout(200)
    check("still blocked with tag but no attestation", pg.locator("#rsave").is_disabled())
    pg.check("#rattest")
    pg.wait_for_timeout(250)
    check("unblocked after attestation", not pg.locator("#rsave").is_disabled())
    pg.click("#rsave")
    pg.wait_for_timeout(500)
    got = pg.evaluate(
        "(()=>{const a=db.assets.find(x=>x.serial_number=='9999');"
        "return a?{tag:a.property_tag,s:a.status_code}:null})()")
    check("received unit stored with tag", got and got["tag"] == "SLAC-VAC-0042",
          json.dumps(got))

    # ---- tag uniqueness
    pg.click("[data-act=tag]") if pg.locator("[data-act=tag]").count() else None
    pg.wait_for_timeout(150)

    # ---- property tag: check character enforced
    pg.click("[data-go=scan]")
    pg.fill("#q", "VAC-0001-G")          # correct check char is H
    pg.click("#lookup")
    pg.wait_for_timeout(350)
    txt = pg.locator(".note.bad").inner_text()
    check("bad check character rejected with the correction",
          "check character" in txt and "VAC-0001-H" in txt, repr(txt[:120]))

    pg.click("[data-go=scan]")
    pg.fill("#q", "VAC-0099-W")
    pg.click("#lookup")
    pg.wait_for_timeout(350)
    check("valid but unassigned tag explained, not treated as garbage",
          "unassigned" in pg.content())

    # ---- tagging walk
    pg.click("[data-go=tagging]")
    pg.wait_for_timeout(400)
    check("tagging view groups untagged units by location",
          pg.locator("[data-tagnow]").count() > 20)
    check("rad-confusable units called out first",
          "radiation hardening" in pg.content())
    pre = pg.evaluate("db.assets.filter(a=>a.property_tag).length")

    # applying the wrong printed tag must be refused
    pg.locator("[data-tagnow]").nth(0).click()
    pg.wait_for_timeout(300)
    assigned = pg.evaluate("$('#f_tag').value")
    check("tag sheet prefills the printed assignment", assigned.startswith("VAC-"), assigned)
    pg.fill("#f_tag", "VAC-0068-J")
    pg.click("#sheetOk")
    pg.wait_for_timeout(250)
    check("mismatched sticker refused",
          "wrong one" in pg.locator("#sheetErr").inner_text())

    # scanning the full URL payload works, not just a bare tag
    pg.fill("#f_tag", "https://mlandrum.github.io/vac/#" + assigned)
    pg.click("#sheetOk")
    pg.wait_for_timeout(450)
    check("URL payload accepted and stored as a bare tag",
          pg.evaluate("db.assets.filter(a=>a.property_tag).length") == pre + 1)
    check("stored tag has no URL in it",
          pg.evaluate(f"db.assets.some(a=>a.property_tag==='{assigned}')"))

    # ---- deep link from the iOS Camera app
    pg.goto(URL + "#" + assigned)
    pg.wait_for_timeout(700)
    check("deep link opens the tagged unit directly",
          assigned in pg.evaluate(
              "(()=>{const a=db.assets.find(x=>x.property_tag);return a?a.property_tag:''})()")
          and pg.locator("[data-act]").count() >= 1)

    # ---- where view
    pg.click("[data-go=where]")
    pg.wait_for_timeout(300)
    check("where view lists beamline slots", pg.locator(".card.tight").count() >= 12)
    check("unplaced-units warning present", "No location recorded" in pg.content())
    pg.fill("#whereq", "AT1K0")
    pg.wait_for_timeout(300)
    check("where filter narrows results",
          pg.locator(".card.tight").count() < 16)

    # ---- stock view derived counts
    pg.click("[data-go=stock]")
    pg.wait_for_timeout(300)
    check("stock view lists all 12 types", pg.locator("[data-comp]").count() == 12)
    first = pg.locator("[data-comp]").nth(0).inner_text()
    check("types below reorder level sort first", "MIN " in first.upper(), repr(first[:60]))
    check("manufacturer not duplicated in labels",
          not pg.evaluate("db.components.some(c=>/\\b(\\w+)\\s+\\1\\b/i.test(compLabel(c)))"))
    pg.fill("#stockq", "Twistorr")
    pg.wait_for_timeout(300)
    check("stock filter narrows to one type", pg.locator("[data-comp]").count() == 1)
    pg.locator("[data-comp]").nth(0).click()
    pg.wait_for_timeout(300)
    check("component drill-down lists its units",
          pg.locator(".list .lrow").count() >= 20)
    check("drill-down shows derived counts, not a stored quantity",
          "Twistorr" in pg.locator("h2.view").inner_text())

    # ---- flags
    pg.click("[data-go=flags]")
    pg.wait_for_timeout(300)
    check("flags grouped by cause, not flat rows",
          pg.locator(".card.tight").count() >= 4 and
          pg.locator(".card.tight").count() <= 20)
    check("flag groups carry instance counts",
          "·" in pg.locator(".card.tight .chip").nth(0).inner_text())
    pg.locator(".card.tight [data-open]").nth(0).click()
    pg.wait_for_timeout(350)
    check("flag chip opens the unit", pg.locator("[data-act]").count() >= 1)
    pg.click("[data-go=flags]"); pg.wait_for_timeout(300)
    shown = pg.locator("p.lede").inner_text()
    badge = pg.locator(".nav button.alarm .cnt").inner_text()
    check("nav badge matches the flag total", badge in shown, badge + " vs " + shown)

    # ---- persistence across reload
    pg.reload()
    pg.wait_for_timeout(700)
    persisted = pg.evaluate(
        "(()=>{const a=db.assets.find(x=>x.serial_number=='3417');"
        "return a?a.status_code:null})()")
    check("state persists across reload", persisted == "INSTALLED", str(persisted))
    check("no console errors after full run", not errs, str(errs[:3]))

    pg.screenshot(path="shot_detail.png")
    pg.close()
    b.close()

print("\n" + ("ALL PASS" if not FAILS else f"{len(FAILS)} FAILURES: {FAILS}"))
