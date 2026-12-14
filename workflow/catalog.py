"""Tenant-private supplier catalogue: CSV upload -> graph partition `tenant_<id>_private`.

products.csv   supplier_id, supplier_name, country, product_id, product_name, device, unit_price_usd, moq, lead_time_days, hs_code, freight_per_unit_usd
certificates.csv  supplier_id, cert_type, cert_number, valid_until (YYYY-MM-DD), jurisdictions (US_FDA;EU_MDR;SG_HSA), scope (device slugs ';' or *), evidence_url

`device` is a device slug (e.g. pulse_oximeter) or a name the ontology resolves. FDA 510(k) clearances are verified against openFDA;
everything else is `self_declared` until a compliance reviewer verifies it (OCC-protected), which unlocks auto-execution.
All-or-nothing: any validation error rejects the whole upload and nothing is written.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from ingest.devices import verify_510k
from ingest.http import HttpClient
from knowledge_graph.base import GraphStore
from knowledge_graph.schema import Edge, EdgeLabel, Vertex, VertexType, edge_id, tenant_partition
from ontology.semantic_resolver import SemanticResolver

PRODUCT_COLS = ["supplier_id", "supplier_name", "product_id", "product_name", "device", "unit_price_usd", "moq", "lead_time_days", "hs_code", "freight_per_unit_usd"]
CERT_COLS = ["supplier_id", "cert_type", "cert_number", "valid_until", "jurisdictions"]
JURS = {"US_FDA", "EU_MDR", "SG_HSA"}


class CatalogError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors[:5]))
        self.errors = errors


def _safe(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def _rows(text: str, required: list[str], label: str, errors: list[str]) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    missing = [c for c in required if c not in (reader.fieldnames or [])]
    if missing:
        errors.append(f"{label}: missing column(s) {', '.join(missing)}")
        return []
    return [{k: (v or "").strip() for k, v in r.items() if k} for r in reader]


class CatalogService:
    def __init__(self, graph: GraphStore, resolver: SemanticResolver, client: HttpClient | None = None, openfda_key: str = ""):
        self.graph, self.resolver, self.client, self.key = graph, resolver, client, openfda_key

    # ------------------------------------------------------------------ import
    def import_csv(self, tenant_id: str, products_csv: str, certs_csv: str | None = None, *, replace: bool = True, verify_online: bool = True) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", tenant_id):
            raise CatalogError(["tenant_id may only contain letters, digits, '_' and '-'"])
        errors: list[str] = []
        prows = _rows(products_csv, PRODUCT_COLS, "products.csv", errors)
        crows = _rows(certs_csv, CERT_COLS, "certificates.csv", errors) if certs_csv else []
        suppliers: dict[str, str] = {}
        products: list[dict[str, Any]] = []
        for i, r in enumerate(prows, start=2):
            where = f"products.csv line {i}"
            slug = self._device_slug(r["device"])
            if slug is None:
                errors.append(f"{where}: device '{r['device']}' is not a known device (use one of the ingested slugs or a resolvable name)")
            try:
                price, moq, lead, freight = Decimal(r["unit_price_usd"]), int(r["moq"]), int(r["lead_time_days"]), Decimal(r["freight_per_unit_usd"])
                if price <= 0 or moq <= 0 or lead < 0 or freight < 0:
                    raise ValueError("values must be positive")
            except (InvalidOperation, ValueError) as exc:
                errors.append(f"{where}: invalid number ({exc})")
                continue
            if not re.fullmatch(r"\d{4,10}", re.sub(r"\D", "", r["hs_code"])):
                errors.append(f"{where}: hs_code '{r['hs_code']}' is not a valid HS/HTS code")
            if not r["supplier_id"] or not r["product_id"]:
                errors.append(f"{where}: supplier_id and product_id are required")
                continue
            suppliers.setdefault(r["supplier_id"], r["supplier_name"])
            products.append({**r, "slug": slug, "price": price, "moq": moq, "lead": lead, "freight": freight})
        certs: list[dict[str, Any]] = []
        for i, r in enumerate(crows, start=2):
            where = f"certificates.csv line {i}"
            try:
                valid_until = date.fromisoformat(r["valid_until"])
            except ValueError:
                errors.append(f"{where}: valid_until '{r['valid_until']}' must be YYYY-MM-DD")
                continue
            jurs = [j.strip() for j in r["jurisdictions"].split(";") if j.strip()]
            bad = [j for j in jurs if j not in JURS]
            if not jurs or bad:
                errors.append(f"{where}: jurisdictions must be from {sorted(JURS)} (got {r['jurisdictions']!r})")
                continue
            if r["supplier_id"] not in suppliers:
                errors.append(f"{where}: supplier_id '{r['supplier_id']}' not in products.csv")
                continue
            scope = [s.strip() for s in (r.get("scope") or "*").split(";") if s.strip()] or ["*"]
            certs.append({**r, "valid_until": valid_until, "jurs": jurs, "scope": scope})
        if not products:
            errors.append("no valid product rows")
        if errors:
            raise CatalogError(errors)

        pk = tenant_partition(tenant_id)
        removed = self.graph.delete_partition(pk) if replace and hasattr(self.graph, "delete_partition") else 0
        eff = date(2020, 1, 1)
        t = _safe(tenant_id)
        for sid, name in suppliers.items():
            self.graph.upsert_vertex(Vertex(id=f"sup:{t}:{_safe(sid)}", vtype=VertexType.SUPPLIER, name=name, partition_key=pk, effective_date=eff,
                                            properties={"supplier_ref": sid, "text": name}))
        for p in products:
            sup, pid = f"sup:{t}:{_safe(p['supplier_id'])}", f"prod:{t}:{_safe(p['product_id'])}"
            self.graph.upsert_vertex(Vertex(id=pid, vtype=VertexType.PRODUCT, name=p["product_name"], partition_key=pk, effective_date=eff,
                                            properties={"unit_price_usd": str(p["price"]), "moq": p["moq"], "lead_time_days": p["lead"], "hs_code": re.sub(r"\D", "", p["hs_code"]),
                                                        "freight_per_unit_usd": str(p["freight"]), "currency": "USD", "device": p["slug"], "text": p["product_name"]}))
            self.graph.upsert_edge(Edge(id=edge_id(EdgeLabel.OFFERS, sup, pid), label=EdgeLabel.OFFERS, source_id=sup, target_id=pid, partition_key=pk, effective_date=eff))
            self.graph.upsert_edge(Edge(id=edge_id(EdgeLabel.IS_TYPE_OF, pid, f"dev:{p['slug']}"), label=EdgeLabel.IS_TYPE_OF, source_id=pid,
                                        target_id=f"dev:{p['slug']}", partition_key=pk, effective_date=eff))
        verified = 0
        cert_reports = []
        for c in certs:
            sup = f"sup:{t}:{_safe(c['supplier_id'])}"
            cid = f"cert:{t}:{_safe(c['supplier_id'])}:{_safe(c['cert_number'] or c['cert_type'])}"
            is_510k = "510(k)" in c["cert_type"] or c["cert_type"].upper().startswith("FDA 510")
            if is_510k and verify_online and self.client is not None:
                dev_codes = {self._product_code(p["slug"]) for p in products if p["supplier_id"] == c["supplier_id"]} - {None}
                ver = verify_510k(self.client, c["cert_number"], suppliers[c["supplier_id"]], next(iter(dev_codes)) if len(dev_codes) == 1 else None, api_key=self.key)
            elif is_510k:
                ver = {"status": "self_declared", "detail": "510(k) number not checked against FDA (offline)"}
            else:
                ver = {"status": "self_declared", "detail": "no public registry check available; compliance review required"}
            verified += ver["status"] == "verified"
            kind = "qms" if "13485" in c["cert_type"] else "market_authorisation"
            self.graph.upsert_vertex(Vertex(
                id=cid, vtype=VertexType.SUPPLIER_CERT, name=f"{c['cert_type']} {c['cert_number']}".strip(), partition_key=pk, effective_date=eff,
                source_url=c.get("evidence_url") or None,
                properties={"cert_type": c["cert_type"], "cert_number": c["cert_number"], "valid_until": c["valid_until"].isoformat(), "cert_class": kind,
                            "scope": {j: c["scope"] for j in c["jurs"]}, "verification": ver, "text": c["cert_type"]}))
            self.graph.upsert_edge(Edge(id=edge_id(EdgeLabel.HOLDS_CERT, sup, cid), label=EdgeLabel.HOLDS_CERT, source_id=sup, target_id=cid, partition_key=pk, effective_date=eff))
            for j in c["jurs"]:
                self.graph.upsert_edge(Edge(id=edge_id(EdgeLabel.SATISFIES_JURISDICTION, cid, f"jur:{j}"), label=EdgeLabel.SATISFIES_JURISDICTION, source_id=cid,
                                            target_id=f"jur:{j}", partition_key=pk, effective_date=eff, properties={"scope": c["scope"]}))
            cert_reports.append({"cert_id": cid, "name": f"{c['cert_type']} {c['cert_number']}", "verification": ver["status"], "detail": ver["detail"]})
        return {"tenant_id": tenant_id, "suppliers": len(suppliers), "products": len(products), "certificates": len(certs), "verified_online": verified,
                "replaced_elements": removed, "certs": cert_reports}

    # ------------------------------------------------------------------ queries / verification
    def list_certs(self, tenant_id: str) -> list[dict[str, Any]]:
        out = []
        for v in self.graph.vertices():  # type: ignore[attr-defined]
            if v.vtype == VertexType.SUPPLIER_CERT and v.partition_key == tenant_partition(tenant_id):
                out.append({"cert_id": v.id, "name": v.name, "valid_until": v.properties["valid_until"], "version": v.version, "verification": v.properties.get("verification")})
        return out

    def summary(self, tenant_id: str) -> dict[str, Any]:
        pk = tenant_partition(tenant_id)
        vs = [v for v in self.graph.vertices() if v.partition_key == pk]  # type: ignore[attr-defined]
        return {"suppliers": sum(v.vtype == VertexType.SUPPLIER for v in vs), "products": sum(v.vtype == VertexType.PRODUCT for v in vs),
                "certificates": sum(v.vtype == VertexType.SUPPLIER_CERT for v in vs)}

    def verify_cert(self, tenant_id: str, cert_id: str, reviewer_id: str, note: str, expected_version: int | None = None) -> dict[str, Any]:
        """Compliance sign-off. Uses OCC: a concurrent change to the certificate rejects this write (StaleWriteError)."""
        if len(note.strip()) < 15:
            raise CatalogError(["a verification note of at least 15 characters is required (what evidence did you check?)"])
        v = self.graph.get_vertex(cert_id, tenant_id)
        if v is None or v.partition_key != tenant_partition(tenant_id) or v.vtype != VertexType.SUPPLIER_CERT:
            raise CatalogError([f"unknown certificate '{cert_id}' for this tenant"])
        ver = {"status": "verified_manual", "detail": note.strip(), "by": reviewer_id, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        saved = self.graph.upsert_vertex(v.model_copy(update={"properties": {**v.properties, "verification": ver}}),
                                         expected_version=expected_version if expected_version is not None else v.version)
        return {"cert_id": cert_id, "verification": ver, "version": saved.version}

    def _device_slug(self, value: str) -> str | None:
        if self.graph.get_vertex(f"dev:{value}", "__system__") is not None:
            return value
        res = self.resolver.resolve(value)
        for c in res.by_kind("device"):
            if self.graph.get_vertex(c.node_id or "", "__system__") is not None:
                return c.node_id.split(":", 1)[1]  # type: ignore[union-attr]
        return None

    def _product_code(self, slug: str) -> str | None:
        v = self.graph.get_vertex(f"dev:{slug}", "__system__")
        return v.properties.get("fda_product_code") if v else None
