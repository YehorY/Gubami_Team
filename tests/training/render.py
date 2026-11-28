"""Task 43: documents in the organiser's layouts (docs/cortea/document_kinds.md, patterns P1-P10), for the training suite.

Every function returns the document text. The layouts copy the practice documents' HTML classes and CSV blocks
(label/value cells, key/value tables, party blocks, line tables, mail messages, receipt rows) so the real reader
parses them the way it parses the organiser's files. Everything named here is invented by the caller.
"""

from __future__ import annotations

import csv
import io
from html import escape

FOOT = "<div class='pfoot'><table class='pfrow'><tr><td class='pf'>Synthetic challenge record</td><td class='pn'></td></tr></table></div>"
NONE = "None recorded"


def _v(value) -> str:
    return NONE if value in (None, "") else str(value)


def _doc(title: str, body_class: str, body: str) -> str:
    return (f"<!doctype html>\n<html lang='en'><head><meta charset='utf-8'><title>{escape(title)}</title></head>"
            f"<body class='{body_class} b0'>{FOOT}{body}</body></html>\n")


def _letterhead(co) -> str:
    return (f"<div class='hd'><span class='co'>{escape(co.name)}</span><span class='run'></span></div>"
            f"<div class='legal'>{escape(co.street)} · {escape(co.city)} · {escape(co.reg)} </div>")


def _lines(header: list[str], rows: list[list]) -> str:
    rows = rows or [[NONE] + ["-"] * (len(header) - 1)]
    head = "".join(f"<th class='l nw'>{escape(h)}</th>" for h in header)
    body = "".join("<tr>" + "".join(f"<td class='l nw'>{escape(_v(c))}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table class='lines tbl-grid '><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _section(title: str, header: list[str], rows: list[list]) -> str:
    return f"<section class='sec'><h3>{escape(title)}</h3>{_lines(header, rows)}</section>"


def _kv(rows: list[tuple[str, object]]) -> str:
    out = []
    for k, v in rows:
        vals = v if isinstance(v, list) else [v]
        out.append(f"<tr><th>{escape(k)}</th><td>" + "".join(f"<div>{escape(_v(x))}</div>" for x in vals) + "</td></tr>")
    return "<table class='kv '>" + "".join(out) + "</table>"


def _party(role: str, name: str, lines: list[str]) -> str:
    return (f"<div><div class='party '><div class='lb'>{escape(role)}</div><div class='addr '>"
            f"<div class='a-name'>{escape(name)}</div>" + "".join(f"<div>{escape(x)}</div>" for x in lines)
            + "</div></div></div>")


def _totals(label: str, amount: str) -> str:
    return f"<table class='totals '><tr class='grand'><th>{escape(label)}</th><td>USD {escape(amount)}</td></tr></table>"


# ------------------------------------------------------------------ the families


def erp_form(co, title: str, ref_label: str, ref: str, cells: list[tuple[str, object]],
             tables: list[tuple[str | None, list[str], list[list]]] = (), totals: tuple[str, str] | None = None) -> str:
    """P1 (div.cell > div.lb + div.vl), with P4 line tables (an h3 section when titled)."""
    cell_html = "".join(f"<div class='cell'><div class='lb'>{escape(k)}</div><div class='vl'>{escape(_v(v))}</div></div>"
                        for k, v in cells)
    tabs = "".join(_section(t, h, r) if t else _lines(h, r) for t, h, r in tables)
    body = (f"<div class='rh'>{escape(co.name)} - {escape(title)} {escape(ref)}</div>{_letterhead(co)}"
            f"<div class='tb'><h1>{escape(title)}</h1><div class='ref'><div class='lb'>{escape(ref_label)}</div>"
            f"<div class='vl'>{escape(ref)}</div></div></div><div class='fx'>{cell_html}</div><div class='body'></div>"
            f"{tabs}{_totals(*totals) if totals else ''}")
    return _doc(f"{title} {ref}", "g-erp v-form t-system_export k-company", body)


def commercial(co, title: str, head_kv: list[tuple[str, object]], parties: list[tuple[str, str, list[str]]],
               fields: list[tuple[str, object]], header: list[str] | None = None, rows: list[list] | None = None,
               totals: tuple[str, str] | None = None, issuer=None, kind: str = "doc") -> str:
    """P2 key/value tables, P5 party blocks, P4 lines, P10 totals. `issuer` (name, street, city, reg) defaults to
    the company."""
    name, street, city, reg = issuer or (co.name, co.street, co.city, co.reg)
    body = (f"<header class='top'><div class='from'><div class='lockup'><div class='lk-text'><div class='lk-name'>"
            f"{escape(name)}</div></div></div><div class='addr small'><div>{escape(street)}</div><div>{escape(city)}</div>"
            f"<div>{escape(reg)}</div></div></div><div class='ttl'><h1>{escape(title)}</h1>{_kv(head_kv)}</div></header>"
            f"<div class='parties'>" + "".join(_party(*p) for p in parties)
            + f"<div class='pf-fields'>{_kv(fields)}</div></div><div class='intro-wrap'></div>"
            + (_lines(header, rows) if header else "") + (_totals(*totals) if totals else ""))
    ref = next((str(v) for k, v in head_kv if k in ("No.", "Invoice no.", "Credit note no.")), "")
    return _doc(f"{title} {ref}", f"g-commercial v-classic t-{kind} k-company", body)


def mono(co, title: str, pairs: list[tuple[str, object]], tables: list[tuple[str | None, list[str], list[list]]]) -> str:
    """P3 dotted key list (goods receipt)."""
    kvm = "".join(f"<div><span class='k'>{escape(k)} <span class='dots'>....</span>:</span><b><div>{escape(_v(v))}</div></b></div>"
                  for k, v in pairs)
    tabs = "".join(_section(t, h, r) if t else _lines(h, r) for t, h, r in tables)
    body = (f"<div class='rh'>{escape(co.name)} - {escape(title)}</div><div class='hd'><span class='co'>{escape(co.name)}"
            f"</span><span></span></div><div>{escape(co.street)} · {escape(co.city)} · {escape(co.reg)} </div>"
            f"<h1>{escape(title)}</h1><div class='kvm'>{kvm}</div>{tabs}")
    return _doc(title, "g-erp v-mono t-acceptance_record k-company", body)


def csv_doc(title: str, source: str, kv: list[tuple[str, object]], tables: list[tuple[str | None, list[str], list[list]]],
            decimal: str = ".") -> str:
    """The organiser's CSV layout: Record/Source, a key/value block, blank line, tables (optionally titled)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["Record", title])
    w.writerow(["Source", source])
    for k, v in kv:
        w.writerow([k, _v(v)])
    for t, header, rows in tables:
        w.writerow([])
        if t:
            w.writerow([t])
        w.writerow(header)
        for r in rows or [[NONE] + ["-"] * (len(header) - 1)]:
            w.writerow([_v(c) if c != "" else "" for c in r])
    return buf.getvalue()


def mail(co, entry: str, searched: list[str], messages: list[tuple[str, str, str, str, str]]) -> str:
    """P6: (sender 'Name (p-x)', to, 'YYYY-MM-DD HH:MM', subject, body)."""
    kv = _kv([("Mail archive search", ", ".join(searched)), ("Messages found", str(len(messages)) if messages else NONE),
              ("Further messages", "no")])
    msgs = "".join(f"<div class='msg'><div class='mh'><span class='f'>{escape(s)}</span><span class='d'>{escape(when)}</span>"
                   f"</div><div class='to'>To: {escape(to)}</div><div class='subj'>{escape(subj)}</div>"
                   f"<div class='b'><p class=''>{escape(text)}</p></div></div>" for s, to, when, subj, text in messages)
    body = (f"<div class='bar'><b>{escape(co.name)}</b><span>{escape(entry)}</span></div>"
            f"<div class='thread'>{escape(co.street)} · {escape(co.city)} · {escape(co.reg)} </div>"
            f"<h1>Correspondence about a ledger entry</h1>{kv}{msgs}")
    return _doc(f"Correspondence about a ledger entry {entry}", "g-mail v-web t-email_thread k-company", body)


def registry(registrar: str, reg: str, entity: str, form: str, incorporated: str, address: str,
             owners: list[tuple[str, str, str]], officers: list[tuple[str, str, str]], owner_title="Shareholders") -> str:
    kv = _kv([("Registration number", reg), ("Entity", entity), ("Legal form", form), ("Jurisdiction", registrar),
              ("Incorporated on", incorporated), ("Status", "active"), ("Registered address", address)])
    body = (f"<header class='head'><div class='who'><div class='rname'>{escape(registrar)}</div></div></header>"
            f"<h1>Company registry extract</h1>{kv}"
            + _section(owner_title, ["Name", "Holding", "Since"], [list(o) for o in owners])
            + _section("Directors and officers", ["Name", "Role", "Appointed on"], [list(o) for o in officers]))
    return _doc(f"Company registry extract {reg}", "g-registry v-gov t-registry_extract k-registry", body)


def receipt(merchant: str, street: str, city: str, number: str, day: str, category: str, net: str, tax: str,
            total: str) -> str:
    """P7 receipt rows."""
    body = (f"<div class='c'><div class='name'>{escape(merchant)}</div><div>{escape(street)}</div><div>{escape(city)}</div>"
            f"</div><div class='dash'></div><div class='c ttl'>Receipt</div><table><tr><td>Receipt No.</td>"
            f"<td class='a'>{escape(number)}</td></tr><tr><td>Date</td><td class='a'>{escape(day)}</td></tr><tr><td>Paid by"
            f"</td><td class='a'>personal card</td></tr></table><div class='dash'></div><table><tr><td>{escape(category)}</td>"
            f"<td class='a'>{escape(net)}</td></tr></table><div class='dash'></div><table><tr class='tot'><td>Tax</td>"
            f"<td class='a'>{escape(tax)}</td></tr><tr class='tot grand'><td>Total</td><td class='a'>USD {escape(total)}"
            f"</td></tr></table>")
    return _doc(f"Receipt {number}", "g-receipt v-slip t-expense_receipt k-company", body)


def wire(co, ref: str, day: str, amount: str, fields: list[tuple[str, object]], bank: str) -> str:
    """wire_instruction: P8 inline header + P10 big amount + P2 fields."""
    body = (f"<header class='top'><div class='lockup'><div class='lk-text'><div class='lk-name'>{escape(co.name)}</div>"
            f"</div></div><div class='addr small'><div>{escape(co.street)}</div><div>{escape(co.city)}</div>"
            f"<div>{escape(co.reg)}</div></div></header><h1>Wire transfer instruction</h1><div class='under'>Wire reference "
            f"<b>{escape(ref)}</b> &nbsp;·&nbsp; Value date <b>{escape(day)}</b></div><div class='hero'><div>"
            f"<div class='lb'>Amount</div><div class='big'>USD {escape(amount)}</div></div></div><div class='grid2'>"
            + _party("To", bank, []) + f"<div>{_kv(fields)}</div></div>")
    return _doc(f"Wire transfer instruction {ref}", "g-payment v-advice t-payment_confirmation k-company", body)


def money(x: float, decimal: str = ".", thousands: bool = True) -> str:
    text = f"{x:,.2f}" if thousands else f"{x:.2f}"
    if decimal == ",":
        text = text.replace(",", "§").replace(".", ",").replace("§", ".")
    return text
