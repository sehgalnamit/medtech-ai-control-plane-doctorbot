"""B2B medical procurement & compliance System 1: spec match, cert-expiry validation, MOQ, Incoterms landed cost, bound quotes."""
from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from core.binding import hash_payload
from core.grounding import CitationBook, FactBook
from core.models import Intent, Signal, System1Result
from domains.base import BaseDomain, Services
from knowledge_graph.schema import EdgeLabel

CENT = Decimal("0.01")
ELEMENTS = ["origin_handling", "main_freight", "insurance", "duty", "destination_handling"]
JUR_NAMES = {"US_FDA": "United States (FDA)", "EU_MDR": "European Union (MDR)", "SG_HSA": "Singapore (HSA)"}


def money(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def _d(x: Any) -> Decimal:
    return Decimal(str(x))


def landed_cost(unit_price: Decimal, qty: int, freight_per_unit: Decimal, duty_pct: Decimal, incoterm: str, params: dict[str, Any]) -> dict[str, Any]:
    """Deterministic landed-cost build-up. Incoterm decides who pays each element, not the total."""
    cm = params["cost_model"]
    goods = unit_price * qty
    freight = freight_per_unit * qty
    insurance = goods * _d(cm["insurance_pct"])
    duty = (goods + freight + insurance) * duty_pct  # customs value on CIF basis
    parts = {
        "goods": goods, "origin_handling": _d(cm["origin_handling_per_order_usd"]), "main_freight": freight,
        "insurance": insurance, "duty": duty, "destination_handling": _d(cm["destination_handling_per_order_usd"]),
    }
    parts = {k: money(v) for k, v in parts.items()}
    total = sum(parts.values(), Decimal("0"))
    terms = params["incoterms"][incoterm]
    seller = sum((parts[e] for e in terms["seller"]), Decimal("0"))
    buyer = sum((parts[e] for e in terms["buyer"]), Decimal("0"))
    return {"parts": parts, "total": money(total), "per_unit": money(total / qty), "seller_invoice": money(parts["goods"] + seller),
            "buyer_direct": money(buyer), "seller_elements": terms["seller"], "buyer_elements": terms["buyer"]}


class B2BSourcingDomain(BaseDomain):
    def system1(self, intent: Intent, svc: Services) -> System1Result:
        cb, fb, signals = CitationBook(), FactBook(), []
        p = self.config.params
        text = " ".join([intent.query, str(intent.params.get("device", "")), str(intent.params.get("incoterm", "")),
                         str(intent.params.get("destination", "")), intent.jurisdiction or ""])
        res = svc.tools.call("resolve_entities", svc.resolver.resolve, text)
        nodes = set(res.node_ids())
        devices = res.by_kind("device")
        if not devices:
            signals.append(Signal(code="NO_ENTITIES", message="the requested product category could not be resolved to a device concept"))
            return System1Result(signals=signals, resolved_node_ids=nodes)
        incoterm = str(intent.params.get("incoterm") or "").upper() or next((c.code for c in res.by_kind("incoterm")), "")
        dest = str(intent.params.get("destination") or intent.jurisdiction or "") or next((c.code for c in res.by_kind("jurisdiction")), "")
        qty = intent.params.get("quantity")
        if qty is None:
            m = re.search(r"(\d[\d,]*)\s*(?:x\s*)?(?:units?|pcs|pieces|boxes|pcs\.)", intent.query, re.I) or re.search(r"qty\s*[:=]?\s*(\d[\d,]*)", intent.query, re.I)
            qty = int(m.group(1).replace(",", "")) if m else None
        missing = [n for n, v in (("quantity", qty), ("incoterm", incoterm), ("destination jurisdiction", dest)) if not v]
        if missing:
            signals.append(Signal(code="INSUFFICIENT_INPUT", message=f"missing required input: {', '.join(missing)}"))
            return System1Result(signals=signals, resolved_node_ids=nodes)
        if incoterm not in p["incoterms"]:
            signals.append(Signal(code="INSUFFICIENT_INPUT", message=f"Incoterm '{incoterm}' is not supported (supported: {', '.join(p['incoterms'])})"))
            return System1Result(signals=signals, resolved_node_ids=nodes)
        qty = int(qty)

        dev_c = devices[0]
        dv = svc.graph.get_vertex(dev_c.node_id or "", svc.tenant_id, svc.as_of)
        if dv is None:
            signals.append(Signal(code="MISSING_GRAPH_PATH", message=f"device '{dev_c.name}' is not in the graph"))
            return System1Result(signals=signals, resolved_node_ids=nodes)

        evaluated = svc.tools.call("catalog_lookup", self._evaluate_candidates, dv, dest, qty, bool(intent.params.get("allow_moq_uplift")), svc, cb, fb, signals)
        eligible = [c for c in evaluated if c["eligible"]]
        structured: dict[str, Any] = {"device": dv.id, "destination": dest, "incoterm": incoterm, "quantity": qty,
                                      "excluded": [{"supplier": c["sup"].id, "reasons": c["reasons"]} for c in evaluated if not c["eligible"]]}
        if not eligible:
            signals.append(Signal(code="NO_COMPLIANT_SUPPLIER", message=f"no supplier satisfies {JUR_NAMES.get(dest, dest)} certification for {dv.name} at quantity {qty}"))
            return System1Result(facts=fb.items, citations=cb.items, signals=signals, structured=structured, resolved_node_ids=nodes | {dv.id})

        duty_notes: list[str] = []
        for c in eligible:
            hs = str(c["prod"].properties["hs_code"])
            duty_pct, note = self._duty(svc, hs, dest, p)
            c["duty_note"] = note
            if note:
                duty_notes.append(note)
            c["landed"] = svc.tools.call("landed_cost_calculator", landed_cost, _d(c["prod"].properties["unit_price_usd"]), c["qty"],
                                         _d(c["prod"].properties["freight_per_unit_usd"]), duty_pct, incoterm, p)
        eligible.sort(key=lambda c: (c["landed"]["per_unit"], c["sup"].id))
        best = eligible[0]
        sup, prod, lc = best["sup"], best["prod"], best["landed"]
        pr = prod.properties
        cid = cb.add(edges=[best["offers_edge"], best["type_edge"]], anchor=dv, snippet=f"{sup.name} offers {prod.name}")
        fb.add(f"Selected supplier {sup.name} offers {prod.name} ({dv.name}) at USD {pr['unit_price_usd']} per unit; MOQ {pr['moq']}; lead time {pr['lead_time_days']} days.", [cid])
        for cert, edges in best["certs"]:
            c2 = cb.add(edges=edges, anchor=cert, snippet=cert.name, source_url=cert.source_url)
            fb.add(f"{sup.name} holds {cert.name}, valid until {cert.properties['valid_until']}, satisfying {JUR_NAMES.get(dest, dest)} for {dv.name}.", [c2])
        parts = lc["parts"]
        c3 = cb.add(edges=[best["offers_edge"]], anchor=prod, snippet="landed cost build-up")
        fb.add(
            f"Landed cost for {best['qty']} units under {incoterm} to {JUR_NAMES.get(dest, dest)}: goods USD {parts['goods']}, origin handling USD {parts['origin_handling']}, "
            f"main freight USD {parts['main_freight']}, insurance USD {parts['insurance']}, duty USD {parts['duty']}, destination handling USD {parts['destination_handling']}; "
            f"total USD {lc['total']} (USD {lc['per_unit']} per unit). Seller invoice USD {lc['seller_invoice']}; buyer-paid direct costs USD {lc['buyer_direct']}.", [c3])
        for alt in eligible[1:3]:
            ac = cb.add(edges=[alt["offers_edge"], alt["type_edge"]], anchor=dv, snippet=f"alternative {alt['sup'].name}")
            fb.add(f"Alternative: {alt['sup'].name} {alt['prod'].name} at landed USD {alt['landed']['per_unit']} per unit (total USD {alt['landed']['total']}).", [ac])
        for ex in [c for c in evaluated if not c["eligible"]]:
            fb.add(f"Excluded: {ex['sup'].name} - {'; '.join(ex['reasons'])}.", ex["cite"])

        if best["qty"] != qty:
            signals.append(Signal(code="MOQ_UPLIFT", message=f"requested {qty} units raised to MOQ {best['qty']} (commitment change)"))
        if best.get("duty_note"):
            code = "DUTY_UNKNOWN" if best["duty_note"].startswith("No duty rate") else "DUTY_UNVERIFIED"
            fb.add(f"Duty caveat: {best['duty_note']}", [c3])
            signals.append(Signal(code=code, message=best["duty_note"]))
        for cert, edges in best["certs"]:
            ver = cert.properties.get("verification")
            if ver and ver.get("status") not in ("verified", "verified_manual"):
                c4 = cb.add(edges=edges, anchor=cert, snippet=f"{cert.name} verification {ver.get('status')}", source_url=cert.source_url)
                fb.add(f"Certificate {cert.name} is NOT independently verified ({ver.get('status')}: {ver.get('detail')}).", [c4])
                signals.append(Signal(code="CERT_UNVERIFIED", message=f"{cert.name}: {ver.get('status')} - {ver.get('detail')}", detail={"cert": cert.id}))
        if best["expiring"]:
            signals.append(Signal(code="CERT_EXPIRING_SOON", message=f"a supplier certificate expires within {p['expiring_soon_days']} days", detail={"supplier": sup.id}))
        ceiling = intent.params.get("price_ceiling_usd")
        if ceiling is not None and lc["per_unit"] > _d(ceiling):
            signals.append(Signal(code="PRICE_ABOVE_CEILING", message=f"landed USD {lc['per_unit']} per unit exceeds the buyer ceiling USD {ceiling}"))
        if lc["total"] > _d(p["approval_threshold_usd"]):
            signals.append(Signal(code="QUOTE_ABOVE_THRESHOLD", message=f"quote total USD {lc['total']} exceeds the USD {p['approval_threshold_usd']} approval threshold"))

        payload = {
            "tenant_id": svc.tenant_id, "as_of": svc.as_of.isoformat(), "supplier_id": sup.id, "product_id": prod.id, "device": dv.id,
            "quantity": best["qty"], "incoterm": incoterm, "destination": dest, "currency": "USD", "unit_price": pr["unit_price_usd"],
            "landed_total": str(lc["total"]), "seller_invoice": str(lc["seller_invoice"]),
            "valid_until": (svc.as_of + timedelta(days=int(p["quote_validity_days"]))).isoformat(),
        }
        structured.update({"selected": {"supplier": sup.id, "product": prod.id, "landed_total": str(lc["total"]), "per_unit": str(lc["per_unit"])},
                           "landed_parts": {k: str(v) for k, v in parts.items()}})
        return System1Result(facts=fb.items, citations=cb.items, signals=signals, structured=structured, action_payload=payload,
                             resolved_node_ids=nodes | {dv.id, sup.id, prod.id})

    def execute(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {"status": "quote_issued", "quote_id": "Q-" + hash_payload(payload)[:10].upper(), "total_usd": payload["landed_total"],
                "supplier_id": payload["supplier_id"], "valid_until": payload["valid_until"]}

    @staticmethod
    def _duty(svc: Services, hs: str, dest: str, params: dict[str, Any]) -> tuple[Decimal, str]:
        """(rate, caveat). Live mode uses the duty table; unverified or missing rates are flagged, never silently assumed."""
        if svc.duties is None:
            return _d(params["duty_pct"].get(hs, {}).get(dest, params["duty_pct_default"])), ""
        row = svc.duties.lookup(hs, dest)
        if row is None:
            return Decimal("0"), f"No duty rate for HS {hs} to {dest} is on file; 0% was assumed and MUST be confirmed"
        rate = _d(row["rate_pct"]) / 100
        if not row["verified"]:
            return rate, f"Duty rate {row['rate_pct']}% for HS {hs} to {dest} is UNVERIFIED ({row['source']})"
        return rate, ""

    # --------------------------------------------------------------------------
    def _evaluate_candidates(self, dv, dest: str, qty: int, allow_uplift: bool, svc: Services, cb: CitationBook, fb: FactBook,
                             signals: list[Signal]) -> list[dict[str, Any]]:
        g, t, a = svc.graph, svc.tenant_id, svc.as_of
        soon = int(self.config.params["expiring_soon_days"])
        out: list[dict[str, Any]] = []
        for ph in g.neighbors(dv.id, t, a, labels=[EdgeLabel.IS_TYPE_OF], direction="in"):
            prod = ph.vertex
            offers = g.neighbors(prod.id, t, a, labels=[EdgeLabel.OFFERS], direction="in")
            if not offers:
                continue
            sup, offers_edge = offers[0].vertex, offers[0].edge
            base_cite = [cb.add(edges=[offers_edge, ph.edge], anchor=dv, snippet=f"{sup.name} offers {prod.name}")]
            cand: dict[str, Any] = {"sup": sup, "prod": prod, "offers_edge": offers_edge, "type_edge": ph.edge, "reasons": [], "certs": [],
                                    "cite": base_cite, "eligible": False, "qty": qty, "expiring": False}
            moq = int(prod.properties["moq"])
            if qty < moq:
                if allow_uplift:
                    cand["qty"] = moq
                else:
                    cand["reasons"].append(f"MOQ not met (requested {qty} < MOQ {moq})")
            have: dict[str, Any] = {"market_authorisation": None, "qms": None}
            expired_kinds: set[str] = set()
            for ch in g.neighbors(sup.id, t, a, labels=[EdgeLabel.HOLDS_CERT], direction="out"):
                cert = ch.vertex
                for jh in g.neighbors(cert.id, t, a, labels=[EdgeLabel.SATISFIES_JURISDICTION], direction="out"):
                    if jh.vertex.id != f"jur:{dest}":
                        continue
                    scope = jh.edge.properties.get("scope", [])
                    if "*" not in scope and dv.properties["slug"] not in scope:
                        continue
                    kind = cert.properties["cert_class"]
                    valid_until = date.fromisoformat(cert.properties["valid_until"])
                    edges = [ch.edge, jh.edge]
                    if valid_until < a:
                        expired_kinds.add(kind)
                        cand["reasons"].append(f"{cert.name} EXPIRED on {valid_until.isoformat()}")
                        cand["cite"].append(cb.add(edges=edges, anchor=cert, snippet=f"{cert.name} expired {valid_until}"))
                        signals.append(Signal(code="CERT_EXPIRED", message=f"{sup.name}: {cert.name} expired on {valid_until}", detail={"supplier": sup.id}))
                        continue
                    have[kind] = (cert, edges)
                    if (valid_until - a).days <= soon:
                        cand["expiring"] = True
            for kind, label in (("market_authorisation", f"no valid market-authorisation certificate for {JUR_NAMES.get(dest, dest)}"),
                                ("qms", "no valid ISO 13485 QMS certificate")):
                if have[kind] is None and kind not in expired_kinds:
                    cand["reasons"].append(label)
            cand["certs"] = [v for v in have.values() if v is not None]
            cand["eligible"] = not cand["reasons"]
            out.append(cand)
        return out
