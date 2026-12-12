"""B2B sourcing graph seed: FICTIONAL suppliers, products, and certificates (illustrative only)."""
from __future__ import annotations

from datetime import date

from knowledge_graph.base import GraphStore
from knowledge_graph.schema import (
    GLOBAL_SUPPLIERS, Edge, EdgeLabel, Vertex, VertexType, edge_id,
)

SUPPLIERS = {
    "aurora": ("Aurora Medical Devices Ltd", "MY"),
    "nordic": ("Nordic Care Supplies AB", "SE"),
    "pacific": ("Pacific Meditech Pte Ltd", "SG"),
    "zenith": ("Zenith Glove Industries Co.", "TH"),
}

# cert key -> (supplier, cert type, number, valid_until, {jurisdiction: scope devices or ["*"]})
CERTS = {
    "aurora_iso": ("aurora", "ISO 13485:2016", "ILL-ISO-A-001", "2029-06-30", {"US_FDA": ["*"], "EU_MDR": ["*"], "SG_HSA": ["*"]}),
    "aurora_ce": ("aurora", "CE certificate (MDR)", "ILL-CE-A-014", "2025-01-31", {"EU_MDR": ["pulse_oximeter", "infusion_pump"]}),  # EXPIRED
    "aurora_510k": ("aurora", "FDA 510(k) clearance", "ILL-K-A-221", "2099-12-31", {"US_FDA": ["pulse_oximeter", "infusion_pump"]}),
    "nordic_iso": ("nordic", "ISO 13485:2016", "ILL-ISO-N-002", "2029-03-31", {"US_FDA": ["*"], "EU_MDR": ["*"], "SG_HSA": ["*"]}),
    "nordic_ce": ("nordic", "CE certificate (MDR)", "ILL-CE-N-031", "2029-03-31", {"EU_MDR": ["pulse_oximeter", "n95_respirator"]}),
    "pacific_iso": ("pacific", "ISO 13485:2016", "ILL-ISO-P-003", "2029-09-30", {"US_FDA": ["*"], "EU_MDR": ["*"], "SG_HSA": ["*"]}),
    "pacific_hsa": ("pacific", "HSA product registration", "ILL-HSA-P-118", "2029-09-30", {"SG_HSA": ["pulse_oximeter"]}),
    "zenith_iso": ("zenith", "ISO 13485:2016", "ILL-ISO-Z-004", "2029-01-31", {"US_FDA": ["*"], "EU_MDR": ["*"], "SG_HSA": ["*"]}),
    "zenith_ce": ("zenith", "CE certificate (MDR)", "ILL-CE-Z-052", "2029-01-31", {"EU_MDR": ["nitrile_gloves"]}),
    "zenith_510k": ("zenith", "FDA registration and listing", "ILL-FDA-Z-077", "2099-12-31", {"US_FDA": ["nitrile_gloves"]}),
}

# product key -> (supplier, name, device slug, unit_price_usd, moq, lead_days, hs_code, freight_per_unit_usd)
PRODUCTS = {
    "aurora_po100": ("aurora", "PO-100 Fingertip Pulse Oximeter", "pulse_oximeter", "18.50", 500, 30, "901819", "0.35"),
    "nordic_poeu": ("nordic", "NC-PO Clinical Pulse Oximeter", "pulse_oximeter", "24.90", 200, 14, "901819", "0.55"),
    "pacific_posg": ("pacific", "PM-SpO2 Pulse Oximeter", "pulse_oximeter", "21.00", 100, 10, "901819", "0.40"),
    "aurora_ip200": ("aurora", "IP-200 Volumetric Infusion Pump", "infusion_pump", "410.00", 20, 45, "901832", "6.50"),
    "zenith_ng300": ("zenith", "ZG-300 Nitrile Exam Gloves (box of 100)", "nitrile_gloves", "3.10", 5000, 21, "401519", "0.06"),
    "nordic_n95": ("nordic", "NC-95 Surgical N95 Respirator", "n95_respirator", "0.62", 10000, 20, "902000", "0.02"),
}


def seed_sourcing(graph: GraphStore) -> dict[str, int]:
    pk = GLOBAL_SUPPLIERS
    eff = date(2022, 1, 1)
    n = {"suppliers": 0, "products": 0, "certs": 0}
    for key, (name, country) in SUPPLIERS.items():
        graph.upsert_vertex(Vertex(id=f"sup:{key}", vtype=VertexType.SUPPLIER, name=name, partition_key=pk, effective_date=eff,
                                   properties={"country": country, "text": f"{name} supplier {country}"}))
        n["suppliers"] += 1
    for key, (sup, ctype, number, valid_until, jurs) in CERTS.items():
        cid = f"cert:{key}"
        # `valid_until` is a property (not expiry_date) on purpose: expired certs must stay visible so System 1 can report CERT_EXPIRED.
        graph.upsert_vertex(Vertex(
            id=cid, vtype=VertexType.SUPPLIER_CERT, name=f"{ctype} {number}", partition_key=pk, effective_date=eff,
            properties={"cert_type": ctype, "cert_number": number, "valid_until": valid_until,
                        "cert_class": "qms" if ctype.startswith("ISO") else "market_authorisation",
                        "scope": {j: s for j, s in jurs.items()}, "text": f"{ctype} {number}"},
            source_url="https://example.invalid/certificate-registry",
        ))
        graph.upsert_edge(Edge(id=edge_id(EdgeLabel.HOLDS_CERT, f"sup:{sup}", cid), label=EdgeLabel.HOLDS_CERT, source_id=f"sup:{sup}", target_id=cid,
                               partition_key=pk, effective_date=eff))
        for j in jurs:
            graph.upsert_edge(Edge(
                id=edge_id(EdgeLabel.SATISFIES_JURISDICTION, cid, f"jur:{j}"), label=EdgeLabel.SATISFIES_JURISDICTION, source_id=cid,
                target_id=f"jur:{j}", partition_key=pk, effective_date=eff, properties={"scope": jurs[j]},
            ))
        n["certs"] += 1
    for key, (sup, name, dev, price, moq, lead, hs, freight) in PRODUCTS.items():
        pid = f"prod:{key}"
        graph.upsert_vertex(Vertex(
            id=pid, vtype=VertexType.PRODUCT, name=name, partition_key=pk, effective_date=eff,
            properties={"unit_price_usd": price, "moq": moq, "lead_time_days": lead, "hs_code": hs, "freight_per_unit_usd": freight,
                        "currency": "USD", "device": dev, "text": name},
        ))
        graph.upsert_edge(Edge(id=edge_id(EdgeLabel.OFFERS, f"sup:{sup}", pid), label=EdgeLabel.OFFERS, source_id=f"sup:{sup}", target_id=pid,
                               partition_key=pk, effective_date=eff))
        graph.upsert_edge(Edge(id=edge_id(EdgeLabel.IS_TYPE_OF, pid, f"dev:{dev}"), label=EdgeLabel.IS_TYPE_OF, source_id=pid,
                               target_id=f"dev:{dev}", partition_key=pk, effective_date=eff))
        n["products"] += 1
    return n
