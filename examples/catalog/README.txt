Example catalogue (all supplier names, prices and certificates are FICTIONAL).

* `products.csv`      - supplier / product rows (device = ingested device slug, e.g. pulse_oximeter, nitrile_gloves, n95_respirator)
* `certificates.csv`  - certificates per supplier. `K262876` is a real FDA 510(k) number belonging to a different company, so FDA verification
                        correctly reports a MISMATCH for "Meridian Pulse Devices Ltd". Use your own supplier's real K-number to see `verified`.

Upload via the UI (Sourcing tab) or: POST /v1/catalog/upload  {"tenant_id": "...", "products_csv": "...", "certificates_csv": "..."}
