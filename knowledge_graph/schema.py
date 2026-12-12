"""Cosmos DB graph / partition schema.

Partitioning
------------
* `global_*`            shared, read-mostly reference graphs (clinical KB, regulatory KB, supplier registry)
* `tenant_<id>_private` tenant-scoped overlays (local protocols, negotiated terms, private memory)

Every vertex/edge document carries `partition_key` (container partition key path `/partition_key`).
A tenant can only ever read `global_*` partitions plus its own private partition, so multi-tenant
SaaS isolation is structural, not a query convention.
"""
from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

GLOBAL_CLINICAL = "global_clinical_kb"
GLOBAL_REGULATORY = "global_regulatory_kb"
GLOBAL_SUPPLIERS = "global_supplier_registry"
GLOBAL_PARTITIONS = (GLOBAL_CLINICAL, GLOBAL_REGULATORY, GLOBAL_SUPPLIERS)


def tenant_partition(tenant_id: str) -> str:
    return f"tenant_{tenant_id}_private"


def visible_partitions(tenant_id: str) -> list[str]:
    return [*GLOBAL_PARTITIONS, tenant_partition(tenant_id)]


class VertexType(str, Enum):
    # Core clinical / regulatory / procurement vertex types
    DRUG = "Drug"
    INGREDIENT = "Ingredient"
    PHARMACOLOGIC_CLASS = "PharmacologicClass"
    CONDITION = "Condition"
    LAB_BIOMARKER = "LabBiomarker"
    MONOGRAPH_SECTION = "MonographSection"
    REGULATORY_RULE = "RegulatoryRule"
    SUPPLIER_CERT = "SupplierCert"
    # Extensions for the regulatory copilot and B2B sourcing domain packs
    DEVICE = "Device"
    JURISDICTION = "Jurisdiction"
    SUBMISSION_DOCUMENT = "SubmissionDocument"
    SUPPLIER = "Supplier"
    PRODUCT = "Product"


class EdgeLabel(str, Enum):
    HAS_INGREDIENT = "HAS_INGREDIENT"
    BELONGS_TO_CLASS = "BELONGS_TO_CLASS"
    CONTRAINDICATED_FOR = "CONTRAINDICATED_FOR"
    INTERACTS_WITH = "INTERACTS_WITH"  # properties: severity (Major|Moderate|Mild), mechanism
    REQUIRES_BIOMARKER_THRESHOLD = "REQUIRES_BIOMARKER_THRESHOLD"
    SUPERSEDED_BY = "SUPERSEDED_BY"
    SATISFIES_JURISDICTION = "SATISFIES_JURISDICTION"
    # Extensions
    HAS_SECTION = "HAS_SECTION"
    CLASSIFIED_AS = "CLASSIFIED_AS"
    REQUIRES_DOCUMENT = "REQUIRES_DOCUMENT"
    OFFERS = "OFFERS"
    IS_TYPE_OF = "IS_TYPE_OF"
    HOLDS_CERT = "HOLDS_CERT"


class Severity(str, Enum):
    MAJOR = "Major"
    MODERATE = "Moderate"
    MILD = "Mild"


class Vertex(BaseModel):
    id: str
    vtype: VertexType
    name: str
    partition_key: str = GLOBAL_CLINICAL
    properties: dict[str, Any] = Field(default_factory=dict)
    codes: dict[str, str] = Field(default_factory=dict)
    source_url: str | None = None
    effective_date: date | None = None
    expiry_date: date | None = None
    version: int = 1

    def text(self) -> str:
        parts = [self.name, *self.codes.values()]
        for key in ("synonyms", "brands"):
            parts += [str(x) for x in self.properties.get(key, [])]
        parts.append(str(self.properties.get("text", "")))
        parts.append(str(self.properties.get("description", "")))
        return " ".join(p for p in parts if p)

    def is_active(self, as_of: date) -> bool:
        if self.effective_date and as_of < self.effective_date:
            return False
        if self.expiry_date and as_of > self.expiry_date:
            return False
        return True


class Edge(BaseModel):
    id: str
    label: EdgeLabel
    source_id: str
    target_id: str
    partition_key: str = GLOBAL_CLINICAL
    properties: dict[str, Any] = Field(default_factory=dict)
    confidence: float = 1.0
    source_url: str | None = None
    effective_date: date | None = None
    expiry_date: date | None = None

    def is_active(self, as_of: date) -> bool:
        if self.effective_date and as_of < self.effective_date:
            return False
        if self.expiry_date and as_of > self.expiry_date:
            return False
        return True


def edge_id(label: EdgeLabel | str, source_id: str, target_id: str) -> str:
    lab = label.value if isinstance(label, EdgeLabel) else label
    return f"{lab}:{source_id}->{target_id}"


def vertex_to_cosmos_doc(v: Vertex, embedding: list[float] | None = None) -> dict[str, Any]:
    doc = v.model_dump(mode="json")
    doc.update({"doc_type": "vertex", "text": v.text()})
    if embedding is not None:
        doc["embedding"] = embedding
    return doc


def edge_to_cosmos_doc(e: Edge) -> dict[str, Any]:
    doc = e.model_dump(mode="json")
    doc["doc_type"] = "edge"
    return doc
