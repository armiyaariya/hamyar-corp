#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""همیار شرکتی — حسابداری تحت‌وب چندارزی با دستیار هوش مصنوعی"""
import json, sqlite3, time, hashlib, secrets, urllib.request, urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler

DB = "/opt/hamyar-corp/data.db"
TOKENS = {}  # token -> expiry

def conn():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c

def init():
    c = conn()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE IF NOT EXISTS parties(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, phone TEXT DEFAULT '', note TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS items(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, unit TEXT DEFAULT 'عدد');
    CREATE TABLE IF NOT EXISTS staff(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, salary REAL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS journal(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, date TEXT, desc TEXT, ref TEXT DEFAULT '', kind TEXT DEFAULT 'manual');
    CREATE TABLE IF NOT EXISTS lines(id INTEGER PRIMARY KEY AUTOINCREMENT, jid INTEGER, acct TEXT,
        dr REAL DEFAULT 0, cr REAL DEFAULT 0, cur TEXT DEFAULT 'IRT', amt REAL DEFAULT 0, rate REAL DEFAULT 1);
    CREATE TABLE IF NOT EXISTS invoices(id INTEGER PRIMARY KEY AUTOINCREMENT, jid INTEGER, no INTEGER, type TEXT,
        party INTEGER, item INTEGER, qty REAL, rate REAL, cur TEXT, total_irt REAL);
    """)
    try: c.execute("ALTER TABLE items ADD COLUMN cost REAL DEFAULT 0")
    except Exception: pass
    try: c.execute("ALTER TABLE items ADD COLUMN qty REAL DEFAULT 0")
    except Exception: pass
    if not c.execute("SELECT 1 FROM settings WHERE k='pin'").fetchone():
        c.execute("INSERT INTO settings VALUES('pin', ?)", (hashlib.sha256(b"1234").hexdigest(),))
    if c.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0:
        c.executemany("INSERT INTO items(name,unit) VALUES(?,?)",
                      [("دلار", "عدد"), ("درهم", "عدد"), ("طلای ۱۸ عیار", "گرم"),
                       ("طلای ۲۴ عیار", "گرم"), ("سکه امامی", "عدد"), ("نفت خام", "بشکه")])
    c.commit(); c.close()

def S(k): 
    c = conn(); r = c.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone(); c.close()
    return r[0] if r else None

def setS(k, v):
    c = conn(); c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, v)); c.commit(); c.close()

def post(jid_cursor, date, desc, lines, kind="manual", ref=""):
    """lines: [(acct, dr, cr, cur, amt, rate)] — dr/cr in IRT"""
    dr = sum(l[1] for l in lines); cr = sum(l[2] for l in lines)
    if abs(dr - cr) > 1: return None, "سند تراز نیست"
    c = jid_cursor
    cur = c.execute("INSERT INTO journal(ts,date,desc,ref,kind) VALUES(?,?,?,?,?)",
              (time.strftime("%Y-%m-%d %H:%M"), date, desc, ref, kind))
    jid = cur.lastrowid
    for (acct, d, cr_, cur2, amt, rate) in lines:
        c.execute("INSERT INTO lines(jid,acct,dr,cr,cur,amt,rate) VALUES(?,?,?,?,?,?,?)",
                  (jid, acct, d, cr_, cur2, amt, rate))
    return jid, None

ACC_CASH, ACC_BANK, ACC_SALES, ACC_COGS, ACC_CAPITAL, ACC_SALARY, ACC_RENT, ACC_OTHER, ACC_FEE = \
    "cash", "bank", "sales", "cogs", "capital", "salary", "rent", "misc", "fee"

def acct_name(a, c):
    if a == ACC_CASH: return "صندوق"
    if a == ACC_BANK: return "بانک"
    if a == ACC_SALES: return "درآمد فروش"
    if a == ACC_COGS: return "بهای تمام‌شده"
    if a == ACC_CAPITAL: return "سرمایه"
    if a == ACC_SALARY: return "هزینه حقوق"
    if a == ACC_RENT: return "اجاره و اداری"
    if a == ACC_OTHER: return "سایر هزینه‌ها"
    if a == ACC_FEE: return "سود/کارمزد حواله"
    if a.startswith("party:"):
        r = c.execute("SELECT name FROM parties WHERE id=?", (a.split(":")[1],)).fetchone()
        return "👤 " + (r[0] if r else "؟")
    if a.startswith("inv:"):
        r = c.execute("SELECT name FROM items WHERE id=?", (a.split(":")[1],)).fetchone()
        return "📦 " + (r[0] if r else "؟")
    return a

def trial(c):
    rows = c.execute("SELECT acct, SUM(dr), SUM(cr) FROM lines GROUP BY acct").fetchall()
    out, td, tc = [], 0, 0
    for a, d, cr in rows:
        b = (d or 0) - (cr or 0)
        td += max(b, 0); tc += max(-b, 0)
        out.append({"acct": a, "name": acct_name(a, c), "dr": max(b, 0), "cr": max(-b, 0)})
    return {"rows": out, "td": td, "tc": tc, "ok": abs(td - tc) < 1}

def api(body, handler):
    act = body.get("act")
    c = conn()
    try:
        if act == "login":
            if hashlib.sha256(body.get("pin", "").encode()).hexdigest() == S("pin"):
                t = secrets.token_hex(16); TOKENS[t] = time.time() + 86400 * 30
                return {"ok": True, "token": t}
            return {"ok": False, "err": "رمز اشتباه است"}
        # --- auth check for everything else: PIN token OR machine apikey ---
        t = body.get("token", "")
        ak = body.get("apikey", "")
        if TOKENS.get(t, 0) < time.time():
            if not ak or ak != (S("apikey") or ""):
                return {"ok": False, "auth": True}
        if t and TOKENS.get(t, 0) >= time.time():
            TOKENS[t] = time.time() + 86400 * 30

        if act == "get_apikey":
            if not S("apikey"):
                setS("apikey", secrets.token_hex(16))
            return {"ok": True, "apikey": S("apikey")}

        if act == "ai_text":
            return {"ok": True, "parsed": ai_parse(body.get("text", ""))}

        if act == "ai_auto":
            p = ai_parse(body.get("text", ""))
            if p.get("kind") in (None, "unknown"):
                return {"ok": False, "err": "متن قابل درک نبود", "parsed": p}
            b = build_post_body(c, p)
            if not b: return {"ok": False, "err": "نوع سند پشتیبانی نمی‌شود", "parsed": p}
            if b["cur"] != "IRT" and not b.get("rate"):
                rates = json.loads(S("rates") or "{}")
                b["rate"] = rates.get("USD" if b["cur"]=="USD" else "AED", 0)
            r2 = api(dict(b, **{"act": "post_tx", "apikey": ak}), handler)
            r2["parsed"] = p; return r2

        if act == "post_parsed":
            p = body.get("parsed", {})
            b = build_post_body(c, p)
            if not b: return {"ok": False, "err": "نوع سند پشتیبانی نمی‌شود"}
            if b["cur"] != "IRT" and not b.get("rate"):
                rates = json.loads(S("rates") or "{}")
                b["rate"] = rates.get("USD" if b["cur"]=="USD" else "AED", 0)
            return api(dict(b, **{"act": "post_tx", "token": t, "apikey": ak}), handler)

        if act == "summary":
            tr = trial(c)
            pnl_ = api({"act": "pnl", "token": body.get("token", ""), "apikey": ak}, handler)
            return {"ok": True, "trial": tr, "pnl": pnl_}

        if act == "data":
            return {"ok": True,
                "parties": [dict(r) for r in c.execute("SELECT * FROM parties ORDER BY id DESC")],
                "items": [dict(r) for r in c.execute("SELECT * FROM items ORDER BY id")],
                "staff": [dict(r) for r in c.execute("SELECT * FROM staff ORDER BY id DESC")],
                "invoices": [dict(r) for r in c.execute("SELECT * FROM invoices ORDER BY id DESC LIMIT 100")],
                "journal": [dict(r) for r in c.execute("SELECT * FROM journal ORDER BY id DESC LIMIT 500")],
                "lines": [dict(r) for r in c.execute("SELECT * FROM lines")],
                "rates": json.loads(S("rates") or "{}"),
                "trial": trial(c),
                "company": S("company") or "شرکت من"}

        if act == "sync":
            results = []
            for op in body.get("push", []):
                cid = str(op.get("cid") or "")
                try:
                    if cid and c.execute("SELECT 1 FROM journal WHERE ref=? LIMIT 1", (cid,)).fetchone():
                        results.append({"cid": cid, "ok": True, "dup": True}); continue
                    b = dict(op.get("body") or {}); b["act"] = op.get("act") or "post_tx"; b["ref"] = cid
                    r = api(dict(b, **{"act": b["act"], "token": t, "apikey": ak}), handler)
                    results.append({"cid": cid, **{k: r.get(k) for k in ("ok", "jid", "err")}})
                except Exception as ex:
                    results.append({"cid": cid, "ok": False, "err": str(ex)[:200]})
            return {"ok": True, "results": results,
                "snapshot": {"parties": [dict(r) for r in c.execute("SELECT * FROM parties ORDER BY id DESC")],
                    "items": [dict(r) for r in c.execute("SELECT * FROM items ORDER BY id")],
                    "staff": [dict(r) for r in c.execute("SELECT * FROM staff ORDER BY id DESC")],
                    "invoices": [dict(r) for r in c.execute("SELECT * FROM invoices ORDER BY id DESC LIMIT 100")],
                    "journal": [dict(r) for r in c.execute("SELECT * FROM journal ORDER BY id DESC LIMIT 500")],
                    "lines": [dict(r) for r in c.execute("SELECT * FROM lines")],
                    "rates": json.loads(S("rates") or "{}"), "trial": trial(c),
                    "company": S("company") or "شرکت من"}}

        if act == "set_pin":
            p = body.get("pin", "")
            if len(p) >= 4:
                setS("pin", hashlib.sha256(p.encode()).hexdigest()); return {"ok": True}
            return {"ok": False, "err": "رمز کوتاه است"}

        if act == "set_company":
            setS("company", body.get("name", "")); return {"ok": True}

        if act == "set_rate":
            rates = json.loads(S("rates") or "{}")
            rates[body["cur"]] = float(body["rate"]); setS("rates", json.dumps(rates))
            return {"ok": True}

        if act == "add_party":
            c.execute("INSERT INTO parties(name,phone) VALUES(?,?)", (body["name"], body.get("phone", "")))
            c.commit(); return {"ok": True, "id": c.execute("SELECT last_insert_rowid()").fetchone()[0]}

        if act == "add_item":
            c.execute("INSERT INTO items(name,unit) VALUES(?,?)", (body["name"], body.get("unit", "عدد")))
            c.commit(); return {"ok": True}

        if act == "add_staff":
            c.execute("INSERT INTO staff(name,salary) VALUES(?,?)", (body["name"], float(body.get("salary", 0))))
            c.commit(); return {"ok": True}

        if act == "post_tx":
            cur = body["cur"] if body.get("cur") in ("IRT", "USD", "AED") else "IRT"
            rate = 1.0 if cur == "IRT" else float(body.get("rate") or 0)
            if cur != "IRT" and rate <= 0: return {"ok": False, "err": "نرخ ارز را وارد کنید"}
            irt = lambda x: round(x * rate)
            date = body.get("date") or time.strftime("%Y-%m-%d")
            k = body["kind"]
            lines = []
            if k == "buy":       # خرید کالا: بدهکار موجودی، بستانکار صندوق/مشتری
                total = round(float(body["qty"]) * float(body["rate"]))  # نرخ همیشه تومانی است
                lines = [(f"inv:{body['item']}", total, 0, cur, float(body["qty"]), rate)]
                if body.get("party"): lines.append((f"party:{body['party']}", 0, total, cur, float(body["qty"]), rate))
                else: lines.append((ACC_CASH, 0, total, cur, total, rate))
                desc = f"خرید {body['qty']} {body.get('unit','')} {body.get('item_name','')} @ {body['rate']} {cur}"
                # میانگین هزینه
                old = c.execute("SELECT COALESCE(qty,0), COALESCE(cost,0) FROM items WHERE id=?", (body["item"],)).fetchone()
                oq, oc = old
                nq = oq + float(body["qty"])
                nc = ((oc * oq + total) / nq) if nq > 0 else total
                c.execute("UPDATE items SET qty=?, cost=? WHERE id=?", (nq, nc, body["item"]))
            elif k == "sell":
                total = round(float(body["qty"]) * float(body["rate"]))
                r = c.execute("SELECT COALESCE(qty,0), COALESCE(cost,0) FROM items WHERE id=?", (body["item"],)).fetchone()
                iq, ic = r
                cogs = round(ic * float(body["qty"]))
                lines = [(f"party:{body['party']}", total, 0, cur, float(body["qty"]), rate)] if body.get("party") else \
                        [(ACC_CASH, total, 0, cur, total, rate)]
                lines.append((ACC_SALES, 0, total, cur, total, rate))
                lines.append((ACC_COGS, cogs, 0, cur, float(body["qty"]), rate))
                lines.append((f"inv:{body['item']}", 0, cogs, cur, float(body["qty"]), rate))
                desc = f"فروش {body['qty']} {body.get('unit','')} {body.get('item_name','')} @ {body['rate']} {cur}"
                c.execute("UPDATE items SET qty=? WHERE id=?", (iq - float(body["qty"]), body["item"]))
            elif k == "hawale":
                # حواله: از حسابی به حسابی دیگر، با دو پا و نرخ تبدیل
                from_acc = body.get("from_acc") or ACC_CASH
                to_acc = body.get("to_acc") or ACC_BANK
                amt1 = float(body.get("amt1") or 0); r1 = float(body.get("rate1") or 0)
                amt2 = float(body.get("amt2") or 0); r2_ = float(body.get("rate2") or 0)
                cur1 = body.get("cur1", "IRT"); cur2 = body.get("cur2", "IRT")
                if cur1 == "IRT": r1 = 1
                if cur2 == "IRT": r2_ = 1
                if amt1 <= 0 or amt2 <= 0: return {"ok": False, "err": "هر دو مبلغ را وارد کنید"}
                if cur1 != "IRT" and r1 <= 0: return {"ok": False, "err": "نرخ ارز پرداختی را وارد کنید"}
                if cur2 != "IRT" and r2_ <= 0: return {"ok": False, "err": "نرخ ارز دریافتی را وارد کنید"}
                out_irt = round(amt1 * (1 if cur1 == "IRT" else r1))
                in_irt = round(amt2 * (1 if cur2 == "IRT" else r2_))
                lines = [(from_acc, 0, out_irt, cur1, amt1, r1), (to_acc, in_irt, 0, cur2, amt2, r2_)]
                diff = in_irt - out_irt
                if diff > 0: lines.append((ACC_FEE, 0, diff, "IRT", diff, 1))    # سود حواله
                elif diff < 0: lines.append((ACC_FEE, -diff, 0, "IRT", -diff, 1))  # ضرر حواله
                desc = body.get("desc") or f"حواله از {acct_name(from_acc, c)} به {acct_name(to_acc, c)}"
                jid, err = post(c, date, desc, lines, kind="hawale", ref=body.get("ref", ""))
                if err: return {"ok": False, "err": err}
                c.commit()
                return {"ok": True, "jid": jid, "diff": diff}
            elif k in ("pay", "rec"):
                amt = irt(float(body["amt"]))
                acc = ACC_BANK if body.get("via") == "bank" else ACC_CASH
                if k == "pay": lines = [(f"party:{body['party']}", 0, amt, cur, float(body["amt"]), rate), (acc, amt, 0, cur, float(body["amt"]), rate)]
                else: lines = [(acc, amt, 0, cur, float(body["amt"]), rate), (f"party:{body['party']}", 0, amt, cur, float(body["amt"]), rate)]
                desc = ("پرداخت به " if k == "pay" else "دریافت از ") + body.get("party_name", "")
            elif k == "capital_in":
                amt = irt(float(body["amt"]))
                lines = [(ACC_CASH, amt, 0, cur, float(body["amt"]), rate), (ACC_CAPITAL, 0, amt, cur, float(body["amt"]), rate)]
                desc = "ورود سرمایه"
            elif k == "capital_out":
                amt = irt(float(body["amt"]))
                lines = [(ACC_CAPITAL, amt, 0, cur, float(body["amt"]), rate), (ACC_CASH, 0, amt, cur, float(body["amt"]), rate)]
                desc = "برداشت سرمایه"
            elif k == "salary":
                amt = irt(float(body["amt"]))
                lines = [(ACC_SALARY, amt, 0, cur, float(body["amt"]), rate), (ACC_CASH, 0, amt, cur, float(body["amt"]), rate)]
                desc = f"حقوق {body.get('staff_name','')}"
            elif k == "expense":
                amt = irt(float(body["amt"]))
                acc = ACC_RENT if body.get("cat") == "rent" else ACC_OTHER
                lines = [(acc, amt, 0, cur, float(body["amt"]), rate), (ACC_CASH, 0, amt, cur, float(body["amt"]), rate)]
                desc = body.get("desc", "هزینه")
            else:
                return {"ok": False, "err": "نوع نامعتبر"}
            jid, err = post(c, date, desc, lines, kind=k, ref=body.get("ref", ""))
            if err: return {"ok": False, "err": err}
            if k in ("buy", "sell"):
                c.execute("INSERT INTO invoices(jid,no,type,party,item,qty,rate,cur,total_irt) VALUES(?,?,?,?,?,?,?,?,?)",
                    (jid, c.execute("SELECT COALESCE(MAX(no),1000)+1 FROM invoices").fetchone()[0],
                     k, body.get("party") or 0, body.get("item") or 0, float(body["qty"]), float(body["rate"]), cur,
                     float(body["qty"]) * float(body["rate"]) * rate))
            c.commit()
            return {"ok": True, "jid": jid}

        if act == "delete_doc":
            c.execute("DELETE FROM lines WHERE jid=?", (body["jid"],))
            c.execute("DELETE FROM invoices WHERE jid=?", (body["jid"],))
            c.execute("DELETE FROM journal WHERE id=?", (body["jid"],)); c.commit()
            return {"ok": True}

        if act == "party_ledger":
            acc = f"party:{body['id']}"
            rows = c.execute("""SELECT j.id, j.date, j.desc, l.dr, l.cr FROM journal j
                JOIN lines l ON l.jid=j.id WHERE l.acct=? ORDER BY j.id""", (acc,)).fetchall()
            b = 0; out = []
            for jid, d, ds, dr, cr in rows:
                b += (dr or 0) - (cr or 0)
                out.append({"jid": jid, "date": d, "desc": ds, "dr": dr or 0, "cr": cr or 0, "bal": b})
            return {"ok": True, "rows": out, "bal": b}

        if act == "pnl":
            sales = -(c.execute("SELECT COALESCE(SUM(dr),0)-COALESCE(SUM(cr),0) FROM lines WHERE acct=?", (ACC_SALES,)).fetchone()[0])
            cogs = c.execute("SELECT COALESCE(SUM(dr),0)-COALESCE(SUM(cr),0) FROM lines WHERE acct=?", (ACC_COGS,)).fetchone()[0]
            sal = c.execute("SELECT COALESCE(SUM(dr),0)-COALESCE(SUM(cr),0) FROM lines WHERE acct=?", (ACC_SALARY,)).fetchone()[0]
            rent = c.execute("SELECT COALESCE(SUM(dr),0)-COALESCE(SUM(cr),0) FROM lines WHERE acct=?", (ACC_RENT,)).fetchone()[0]
            misc = c.execute("SELECT COALESCE(SUM(dr),0)-COALESCE(SUM(cr),0) FROM lines WHERE acct=?", (ACC_OTHER,)).fetchone()[0]
            fee = -(c.execute("SELECT COALESCE(SUM(dr),0)-COALESCE(SUM(cr),0) FROM lines WHERE acct=?", (ACC_FEE,)).fetchone()[0])
            gross = sales - cogs; net = gross + fee - sal - rent - misc
            return {"ok": True, "sales": sales, "cogs": cogs, "gross": gross, "salary": sal, "rent": rent,
                    "misc": misc, "fee": fee, "net": net, "expenses": sal + rent + misc}

        if act == "invoice":
            r = c.execute("SELECT * FROM invoices WHERE jid=?", (body["jid"],)).fetchone()
            if not r: return {"ok": False, "err": "فاکتور نیست"}
            j = c.execute("SELECT * FROM journal WHERE id=?", (body["jid"],)).fetchone()
            party = c.execute("SELECT name,phone FROM parties WHERE id=?", (r[4],)).fetchone() or ("نقدی", "")
            item = c.execute("SELECT name,unit FROM items WHERE id=?", (r[5],)).fetchone() or ("", "")
            return {"ok": True, "inv": {"no": r[2], "type": r[3], "qty": r[6], "rate": r[7], "cur": r[8],
                    "total": r[6] * r[7], "date": j[2], "company": S("company") or "شرکت",
                    "party": party[0], "party_phone": party[1], "item": item[0], "unit": item[1]}}

        if act == "chart_data":
            months = []
            import datetime as _dt
            today = _dt.date.today()
            for i in range(5, -1, -1):
                m = (today.month - i - 1) % 12 + 1
                y = today.year - ((today.month - i - 1) // 12)
                a, b = f"{y}-{m:02d}-01", f"{y}-{m:02d}-31"
                rows = c.execute("SELECT j.kind, COALESCE(SUM(l.dr),0), COALESCE(SUM(l.cr),0) FROM journal j JOIN lines l ON l.jid=j.id WHERE j.date>=? AND j.date<=? GROUP BY j.kind", (a, b)).fetchall()
                inc = sum(cr - dr for k, dr, cr in rows if k in ("sell", "rec", "capital", "fee"))
                exp = sum(dr - cr for k, dr, cr in rows if k in ("buy", "pay", "salary", "rent", "misc", "expense"))
                months.append({"m": f"{m:02d}", "inc": inc, "exp": exp})
            tops = c.execute("""SELECT i.name, SUM(l.cr-l.dr) v FROM lines l JOIN journal j ON j.id=l.jid
                JOIN invoices iv ON iv.jid=j.id JOIN items i ON i.id=iv.item WHERE j.kind='sell'
                GROUP BY i.name ORDER BY v DESC LIMIT 5""").fetchall()
            return {"ok": True, "months": months, "tops": [{"n": n, "v": v} for n, v in tops]}

        if act == "settle":
            pid = body["id"]
            acc = f"party:{pid}"
            bal = c.execute("SELECT COALESCE(SUM(dr),0)-COALESCE(SUM(cr),0) FROM lines WHERE acct=?", (acc,)).fetchone()[0]
            if bal == 0: return {"ok": False, "err": "این طرف‌حساب تسویه است"}
            p = c.execute("SELECT name FROM parties WHERE id=?", (pid,)).fetchone()
            import datetime as _d
            _td = _d.date.today().isoformat()
            if bal > 0:  # طلبکاریم → نقدی گرفتیم
                jid, err = post(c, _td, f"تسویه با {p[0]} — دریافت", [(ACC_CASH, bal, 0), (acc, 0, bal)], kind="rec")
            else:
                jid, err = post(c, _td, f"تسویه با {p[0]} — پرداخت", [(acc, -bal, 0), (ACC_CASH, 0, -bal)], kind="pay")
            if err: return {"ok": False, "err": err}
            c.commit()
            return {"ok": True, "jid": jid, "bal": 0}

        if act == "backup":
            return {"ok": True, "data": {
                "parties": [dict(r) for r in c.execute("SELECT * FROM parties")],
                "items": [dict(r) for r in c.execute("SELECT * FROM items")],
                "staff": [dict(r) for r in c.execute("SELECT * FROM staff")],
                "journal": [dict(r) for r in c.execute("SELECT * FROM journal")],
                "lines": [dict(r) for r in c.execute("SELECT * FROM lines")],
                "invoices": [dict(r) for r in c.execute("SELECT * FROM invoices")]}}
        return {"ok": False, "err": "act?"}
    except Exception as e:
        return {"ok": False, "err": str(e)}
    finally:
        c.close()

PRICES_CACHE = {"ts": 0, "data": None}
def get_prices():
    import subprocess, time as t
    if PRICES_CACHE["data"] and t.time() - PRICES_CACHE["ts"] < 600:
        return PRICES_CACHE["data"]
    out = {}
    def curl(url):
        r = subprocess.run(["curl", "-sL", "--max-time", "20", url, "-H", "User-Agent: Mozilla/5.0"],
                           capture_output=True, text=True).stdout
        try: return json.loads(r)
        except Exception: return None
    # طلا (اونس دلار)
    g = curl("https://api.gold-api.com/price/XAU")
    if g and g.get("price"): out["xau_usd"] = round(g["price"], 2)
    # نفت WTI و برنت
    for sym, k in (("CL=F", "oil_wti"), ("BZ=F", "oil_brent")):
        y = curl("https://query1.finance.yahoo.com/v8/finance/chart/" + sym + "?interval=1d&range=1d")
        try:
            m = y["chart"]["result"][0]["meta"]
            out[k] = round(m.get("regularMarketPrice") or m.get("previousClose"), 2)
        except Exception: pass
    # دلار و درهم تومانی (حدودی — نرخ رسمی بین‌بانکی)
    e = curl("https://open.er-api.com/v6/latest/USD")
    if e and e.get("rates"):
        irr = e["rates"].get("IRR")
        if irr: out["usd_irt"] = round(irr / 10)
        out["aed_usd"] = e["rates"].get("AED")
    if out.get("xau_usd") and out.get("usd_irt"):
        out["gold18_irt"] = round(out["xau_usd"] / 31.1035 * 0.75 * out["usd_irt"])
        out["gold18_usd"] = round(out["xau_usd"] / 31.1035 * 0.75, 2)
    if out.get("usd_irt") and out.get("aed_usd"):
        out["aed_irt"] = round(out["usd_irt"] / out["aed_usd"])
    PRICES_CACHE["ts"] = t.time(); PRICES_CACHE["data"] = out
    return out

NEWS_CACHE = {"ts": 0, "data": []}
NEWS_SOURCES = [
    ("تجارت‌نیوز", "https://www.tejaratnews.com/rss"),
    ("دنیای اقتصاد", "https://donya-e-eqtesad.com/rss"),
    ("مهر — اقتصاد", "https://www.mehrnews.com/rss/tp/289"),
]
NEWS_CATS = [
    ("نفت", r"نفت|اوپک|برنت|بنزین|پالایش|گاز"),
    ("طلا", r"طلا|سکه|اونس"),
    ("امارات", r"امارات|درهم|دبی|ابوظبی"),
    ("بورس", r"بورس|سهام|فرابورس|شاخص"),
]
def get_news():
    import re, html as _h, subprocess, time as t
    if NEWS_CACHE["data"] and t.time() - NEWS_CACHE["ts"] < 1800:
        return NEWS_CACHE["data"]
    items, seen = [], set()
    for src, url in NEWS_SOURCES:
        try:
            rss = subprocess.run(["curl", "-sL", "--max-time", "15", url,
                "-H", "User-Agent: Mozilla/5.0"], capture_output=True, text=True).stdout
            for m in re.findall(r"<item>(.*?)</item>", rss, re.S)[:12]:
                ti = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", m, re.S)
                li = re.search(r"<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>", m, re.S)
                dt = re.search(r"<pubDate>(.*?)</pubDate>", m, re.S)
                if not ti: continue
                tt = _h.unescape(ti.group(1)).strip()
                if not re.search(r"[\u0600-\u06FF]", tt) or tt in seen: continue
                seen.add(tt)
                cat = "ایران"
                for cname, pat in NEWS_CATS:
                    if re.search(pat, tt): cat = cname; break
                items.append({"cat": cat, "t": tt, "url": (li.group(1).strip() if li else ""),
                              "s": src, "d": dt.group(1) if dt else ""})
        except Exception:
            pass
    if items:
        NEWS_CACHE["ts"] = t.time(); NEWS_CACHE["data"] = items[:24]
    return NEWS_CACHE["data"]

def resolve_acc(c, name):
    if not name: return ACC_CASH
    n = name.strip()
    if "بانک" in n: return ACC_BANK
    if "صندوق" in n or "نقد" in n: return ACC_CASH
    r = c.execute("SELECT id,name FROM parties WHERE name=? OR name LIKE ? ORDER BY id LIMIT 1",
                  (n, "%" + n + "%")).fetchone()
    if not r:
        c.execute("INSERT INTO parties(name) VALUES(?)", (n,)); c.commit()
        r = c.execute("SELECT id,name FROM parties WHERE name=?", (n,)).fetchone()
    return f"party:{r['id']}"

def build_post_body(c, p):
    """parsed AI dict → post_tx body (server-side mapping)"""
    body = {"cur": p.get("cur") or "IRT"}
    k = p["kind"]
    if k in ("buy", "sell"):
        name = p.get("item_name") or "کالا"
        it = c.execute("SELECT id,name,unit FROM items WHERE name=? OR name LIKE ? ORDER BY id LIMIT 1",
                       (name, "%" + name + "%")).fetchone()
        if not it:
            for kw, n in (("دلار","دلار"),("درهم","درهم"),("طلا","طلای ۱۸ عیار"),("سکه","سکه امامی"),("نفت","نفت خام")):
                if kw in name:
                    it = c.execute("SELECT id,name,unit FROM items WHERE name=?", (n,)).fetchone()
                    if it: break
        if not it:
            c.execute("INSERT INTO items(name,unit) VALUES(?,?)", (name, "عدد")); c.commit()
            it = c.execute("SELECT id,name,unit FROM items WHERE name=?", (name,)).fetchone()
        body.update(kind=k, item=it["id"], item_name=it["name"], unit=it["unit"],
                    qty=float(p.get("qty") or 0), rate=float(p.get("rate") or 0))
        pt = p.get("party")
        if pt:
            r = c.execute("SELECT id,name FROM parties WHERE name=? OR name LIKE ? ORDER BY id LIMIT 1",
                          (pt, "%" + pt + "%")).fetchone()
            if not r:
                c.execute("INSERT INTO parties(name) VALUES(?)", (pt,)); c.commit()
                r = c.execute("SELECT id,name FROM parties WHERE name=?", (pt,)).fetchone()
            body.update(party=r["id"], party_name=r["name"])
        else:
            body.update(party=0, party_name="")
    elif k in ("pay", "rec"):
        pt = p.get("party") or "ناشناس"
        r = c.execute("SELECT id,name FROM parties WHERE name=? OR name LIKE ? ORDER BY id LIMIT 1",
                      (pt, "%" + pt + "%")).fetchone()
        if not r:
            c.execute("INSERT INTO parties(name) VALUES(?)", (pt,)); c.commit()
            r = c.execute("SELECT id,name FROM parties WHERE name=?", (pt,)).fetchone()
        body.update(kind=k, party=r["id"], party_name=r["name"], amt=float(p.get("amt") or 0))
    elif k == "hawale":
        amt1 = float(p.get("amt1") or 0); amt2 = float(p.get("amt2") or 0)
        cur1 = p.get("cur1") or "IRT"; cur2 = p.get("cur2") or "IRT"
        body.update(kind="hawale",
                    from_acc=resolve_acc(c, p.get("from") or "صندوق"),
                    to_acc=resolve_acc(c, p.get("to") or "بانک"),
                    amt1=amt1, cur1=cur1,
                    amt2=amt2, cur2=cur2,
                    desc=p.get("desc") or "")
        # نرخ‌های تبدیل از تنظیمات یا قیمت لحظه‌ای اگر داده نشده
        rates = json.loads(S("rates") or "{}")
        try:
            px = get_prices()
            rates.setdefault("USD", px.get("usd_irt", 0))
            rates.setdefault("AED", px.get("aed_irt", 0))
        except Exception: pass
        r1 = float(p.get("rate1") or rates.get(cur1, 0) or 0) if cur1 != "IRT" else 1
        r2 = float(p.get("rate2") or rates.get(cur2, 0) or 0) if cur2 != "IRT" else 1
        if body["cur1"] != "IRT": body["rate1"] = r1
        if body["cur2"] != "IRT": body["rate2"] = r2
        # اگر یک پا مبلغ نداشت، خودمان محاسبه کنیم
        if amt1 > 0 and amt2 <= 0 and r1 and r2:
            body["amt2"] = round(amt1 * r1 / r2, 2)
        elif amt2 > 0 and amt1 <= 0 and r1 and r2:
            body["amt1"] = round(amt2 * r2 / r1, 2)
        return body
    elif k in ("expense", "salary", "capital_in", "capital_out"):
        body.update(kind=k, amt=float(p.get("amt") or 0), desc=p.get("desc") or "",
                    staff_name=p.get("staff_name") or "",
                    cat="rent" if "اجاره" in (p.get("desc") or "") else "other")
    else:
        return None
    return body

def _llm(messages):
    """messages list → text via pollinations POST → GET → Groq (با صبر روی محدودیت ۴۵ ثانیه‌ای)"""
    for attempt in range(3):
        try:
            import subprocess, time as _t
            body = json.dumps({"model": "openai-fast", "messages": messages})
            out = subprocess.run(["curl", "-s", "--max-time", "90", "-X", "POST",
                                  "https://text.pollinations.ai/openai",
                                  "-H", "Content-Type: application/json", "-d", body],
                                 capture_output=True, text=True).stdout
            try: d = json.loads(out)
            except Exception: d = None
            if d and d.get("status"):
                try:
                    import urllib.parse as up
                    gurl = "https://text.pollinations.ai/" + up.quote(messages[-1]["content"]) + "?model=openai-fast"
                    out2 = subprocess.run(["curl", "-s", "--max-time", "90", gurl],
                                          capture_output=True, text=True).stdout
                    low = out2.lower()
                    if "error" not in low and "limit" not in low and "not found" not in low and "{" in out2 and out2.strip():
                        return out2
                except Exception: pass
                try:
                    key = open("/root/.groq-key").read().strip()
                    gb = json.dumps({"model": "openai/gpt-oss-20b", "messages": messages})
                    out3 = subprocess.run(["curl", "-s", "--max-time", "60",
                                           "https://api.groq.com/openai/v1/chat/completions",
                                           "-H", "Authorization: Bearer " + key,
                                           "-H", "Content-Type: application/json", "-d", gb],
                                          capture_output=True, text=True).stdout
                    g = json.loads(out3)
                    return g["choices"][0]["message"]["content"]
                except Exception: pass
                _t.sleep(46 if attempt < 2 else 0)
                continue
            if d and d.get("choices"):
                return d["choices"][0].get("message", {}).get("content", "")
        except Exception:
            if attempt == 1: return None
    return None

CHAT_SYS = """تو دستیار مالی و حسابدار شرکت صرافی/طلا/نفتی در ایران هستی. همیشه فارسی جواب بده.
فقط یک JSON برگردان، بدون هیچ متن دیگری:
{"reply":"پاسخ کوتاه و مفید فارسی به کاربر","action":null}
اگر کاربر خواست چیزی ثبت/محاسبه/وارد شود، action را پر کن:
{"kind":"buy|sell","item_name":"...","qty":n,"rate":n,"cur":"IRT|USD|AED","party":"نام یا خالی"}
{"kind":"pay|rec","party":"نام","amt":مبلغ تومان}
{"kind":"expense","amt":n,"desc":"..."} | {"kind":"salary","staff_name":"...","amt":n}
{"kind":"capital_in|capital_out","amt":n} | {"kind":"add_party","name":"...","phone":"..."}
{"kind":"add_item","name":"...","unit":"..."}
{"kind":"hawale","from":"صندوق|بانک|نام طرف‌حساب","to":"...","amt1":مبلغ پرداختی,"cur1":"IRT|USD|AED","amt2":مبلغ دریافتی,"cur2":"IRT|USD|AED","desc":"..."}
مهم: حواله (تبدیل پول بین دو حساب) همیشه فقط یک آبجکت hawale است، هرگز دو آبجکت جدا نده.
محاسبات را خودت انجام بده (مثلاً نرخ×مقدار، سود، تبدیل ارز) و در reply توضیح بده. اگر فقط سؤال بود action=null."""

def ai_chat(history):
    # زمینه واقعی شرکت
    try:
        c = conn()
        tr = trial(c)
        cash = sum(r["dr"] - r["cr"] for r in tr["rows"] if r["acct"] in ("cash","bank"))
        pnl_ = api({"act":"pnl","apikey":S("apikey") or "x"}, None)
        parties = [r["name"] for r in c.execute("SELECT name FROM parties ORDER BY id DESC LIMIT 10")]
        items = [(r["name"], round(r["qty"] or 0,2)) for r in c.execute("SELECT name,qty FROM items WHERE qty>0")]
        recent = [j["desc"] for j in c.execute("SELECT desc FROM journal ORDER BY id DESC LIMIT 8")]
        c.close()
        ctx = "وضعیت فعلی شرکت: صندوق={} تومان | سود خالص={} تومان | فروش={} | طرف‌حساب‌ها={} | موجودی={} | اسناد اخیر={}".format(
            cash, pnl_["net"], pnl_["sales"], "، ".join(parties) or "-", items or "-", " | ".join(recent) or "-")
    except Exception:
        ctx = ""
    px = ""
    try: px = "نرخ‌های لحظه‌ای: " + json.dumps(get_prices(), ensure_ascii=False)
    except Exception: pass
    msgs = [{"role": "system", "content": CHAT_SYS + "\n" + ctx + "\n" + px}] + history[-8:]
    txt = _llm(msgs)
    if not txt: return {"reply": "سرویس هوش مصنوعی در دسترس نیست — چند لحظه بعد دوباره بفرست.", "action": None}
    # اگر مدل JSON خام یا لیست برگرداند، خودم استخراج می‌کنم
    try:
        try: p = json.loads(txt)
        except Exception:
            s = txt[txt.find("{"):txt.rfind("}") + 1]
            p = json.loads(s)
        if isinstance(p, dict) and "kind" in p:
            return {"reply": "سند آماده ثبت است — تأیید کنید:", "action": p}
        if isinstance(p, list) and len(p) >= 2:
            pay = next((x for x in p if x.get("kind") == "pay"), None)
            rec = next((x for x in p if x.get("kind") == "rec"), None)
            if pay and rec:
                return {"reply": "حواله آماده ثبت است — تأیید کنید:", "action": {
                    "kind": "hawale", "from": pay.get("party") or "صندوق", "to": rec.get("party") or "بانک",
                    "amt1": pay.get("amt"), "cur1": pay.get("cur") or "IRT",
                    "amt2": rec.get("amt"), "cur2": rec.get("cur") or "IRT"}}
        if isinstance(p, dict) and p.get("reply"):
            return {"reply": p["reply"], "action": p.get("action")}
    except Exception: pass
    return {"reply": txt.strip()[:500], "action": None}

def ai_parse(text):
    """دستیار هوشمند: متن فارسی → دستور ساختاریافته"""
    prompt = """تو دستیار حسابداری هستی. متن فارسی کاربر را به JSON تبدیل کن. فقط JSON برگردان، هیچ متن دیگری ننویس.
ساختارها:
- خرید/فروش کالا: {"kind":"buy" یا "sell","item_name":"نام کالا","qty":عدد,"rate":نرخ,"cur":"IRT|USD|AED","party":"نام مشتری یا خالی"}
- دریافت/پرداخت از مشتری: {"kind":"rec" یا "pay","party":"نام","amt":مبلغ تومان}
- حواله: {"kind":"hawale","from":"صندوق|بانک|نام طرف‌حساب","to":"...","amt1":مبلغ پرداختی,"cur1":"IRT|USD|AED","amt2":مبلغ دریافتی,"cur2":"IRT|USD|AED"}
- ثبت مشتری جدید: {"kind":"add_party","name":"نام","phone":"شماره یا خالی"}
- ثبت کالای جدید: {"kind":"add_item","name":"نام","unit":"واحد"}
- هزینه: {"kind":"expense","amt":مبلغ,"desc":"شرح"}
- حقوق: {"kind":"salary","staff_name":"نام","amt":مبلغ}
- سرمایه: {"kind":"capital_in" یا "capital_out","amt":مبلغ}
اگر ارز ذکر نشده IRT است. اگر معلوم نیست، {"kind":"unknown"} بده.
متن: """ + text
    txt = _llm([{"role": "user", "content": prompt}])
    if not txt: return {"kind": "unknown", "err": "busy"}
    try:
        try: p = json.loads(txt)                      # لیست یا آبجکت کامل
        except Exception:
            s = txt[txt.find("{"):txt.rfind("}") + 1]
            p = json.loads(s)
        if isinstance(p, dict) and "kind" in p: return p
        if isinstance(p, dict) and "action" in p and p["action"]: p = p["action"]
    except Exception:
        p = None
    # اگر لیست pay+rec برگرداند → حواله بساز
    try:
        if isinstance(p, list) and len(p) >= 2:
            pay = next((x for x in p if x.get("kind") == "pay"), None)
            rec = next((x for x in p if x.get("kind") == "rec"), None)
            if pay and rec:
                return {"kind": "hawale",
                        "from": pay.get("party") or "صندوق", "to": rec.get("party") or "بانک",
                        "amt1": pay.get("amt"), "cur1": pay.get("cur") or "IRT",
                        "amt2": rec.get("amt"), "cur2": rec.get("cur") or "IRT"}
        if isinstance(p, list) and p and isinstance(p[0], dict) and p[0].get("kind"):
            return p[0]
    except Exception: pass
    try: open("/opt/hamyar-corp/ai-debug.log", "a").write("PARSE_RAW:" + txt[:300] + "\n")
    except Exception: pass
    return {"kind": "unknown"}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)
    def do_GET(self):
        if self.path == "/prices":
            return self._send(200, json.dumps({"ok": True, "prices": get_prices()}, ensure_ascii=False))
        if self.path == "/news":
            return self._send(200, json.dumps({"ok": True, "news": get_news()}, ensure_ascii=False))
        if self.path.split("?")[0] == "/":
            with open("/opt/hamyar-corp/index.html", encoding="utf-8") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif self.path == "/manifest.json":
            with open("/opt/hamyar-corp/manifest.json", encoding="utf-8") as f:
                self._send(200, f.read(), "application/json")
        elif self.path == "/icon.png":
            with open("/opt/hamyar-corp/icon.png", "rb") as f:
                self._send(200, f.read(), "image/png")
        elif self.path == "/logo.svg":
            with open("/opt/hamyar-corp/logo.svg", "rb") as f:
                self._send(200, f.read(), "image/svg+xml")
        elif self.path == "/app.apk":
            with open("/opt/hamyar-corp/app.apk", "rb") as f:
                self._send(200, f.read(), "application/vnd.android.package-archive")
        else:
            self._send(404, "nope", "text/plain")
    def do_POST(self):
        try:
            ln = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(ln) or b"{}")
        except Exception:
            return self._send(400, '{"ok":false,"err":"bad json"}')
        if self.path == "/api":
            return self._send(200, json.dumps(api(body, self), ensure_ascii=False))
        if self.path == "/chat":
            hist = body.get("messages", [])
            if not hist: return self._send(200, '{"ok":false,"err":"empty"}')
            return self._send(200, json.dumps({"ok": True, "res": ai_chat(hist)}, ensure_ascii=False))
        if self.path == "/ai":
            return self._send(200, json.dumps({"ok": True, "parsed": ai_parse(body.get("text", ""))}, ensure_ascii=False))
        self._send(404, '{"ok":false}')

if __name__ == "__main__":
    init()
    import ssl, threading
    from http.server import ThreadingHTTPServer
    def tls():
        try:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain("/etc/letsencrypt/live/82-148-232-56.sslip.io/fullchain.pem",
                                "/etc/letsencrypt/live/82-148-232-56.sslip.io/privkey.pem")
            srv = ThreadingHTTPServer(("0.0.0.0", 9443), H)
            srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
            srv.serve_forever()
        except Exception as e:
            open("/opt/hamyar-corp/tls.log", "a").write(str(e) + "\n")
    threading.Thread(target=tls, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8899), H).serve_forever()
