"""Rebuild the vendored Stripe self-serve billing subset from a full stripe/openapi download.

Usage:
    python tests/fixtures/stripe_selfserve/extract.py spec3.json fixtures3.json OUT_DIR
See README.md in this directory for the source URLs and the commit the subset came from.

The operations are large (Checkout alone documents hundreds of parameters), so only
what the tests check is kept: per operation, the names of the documented request
parameters (form fields for POST, query parameters for GET), and per schema its
`required` list and property names. Fixture objects are copied verbatim.
"""

from __future__ import annotations

import json
import sys
from typing import Any

OPERATIONS = (
    ("post", "/v1/checkout/sessions"),
    ("post", "/v1/customers"),
    ("get", "/v1/customers/search"),
    ("post", "/v1/billing_portal/sessions"),
    ("post", "/v1/products"),
    ("get", "/v1/products/{id}"),
    ("post", "/v1/products/{id}"),
    ("get", "/v1/prices"),
    ("post", "/v1/prices"),
    ("post", "/v1/prices/{price}"),
    ("get", "/v1/coupons/{coupon}"),
    ("post", "/v1/coupons"),
    ("get", "/v1/billing/meters"),
    ("post", "/v1/billing/meters"),
    ("post", "/v1/invoiceitems"),
    ("post", "/v1/invoices"),
    ("post", "/v1/invoices/{invoice}/finalize"),
)
SCHEMAS = (
    "billing.meter",
    "billing_portal.session",
    "checkout.session",
    "coupon",
    "customer",
    "event",
    "invoice",
    "invoiceitem",
    "price",
    "product",
    "subscription",
)
RESOURCES = SCHEMAS
EVENT_TYPES = (
    "checkout.session.completed",
    "customer.subscription.created",
    "customer.subscription.deleted",
    "customer.subscription.updated",
    "invoice.paid",
    "invoice.payment_failed",
)


def _load(path: str) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _dump(obj: object, path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, sort_keys=True)
        f.write("\n")


def _params(op: dict[str, Any], method: str) -> list[str]:
    if method == "get":
        return sorted(p["name"] for p in op.get("parameters", []) if p["in"] == "query")
    body = op["requestBody"]["content"]["application/x-www-form-urlencoded"]["schema"]
    return sorted(body.get("properties", {}))


def _nested(op: dict[str, Any], method: str) -> dict[str, list[str]]:
    """Second-level form fields (`line_items[0][price]`, `recurring[meter]`)."""
    if method == "get":
        return {}
    body = op["requestBody"]["content"]["application/x-www-form-urlencoded"]["schema"]
    out: dict[str, list[str]] = {}
    for name, prop in body.get("properties", {}).items():
        node = prop.get("items", prop)
        if "properties" in node:
            out[name] = sorted(node["properties"])
    return out


def main(spec_path: str, fix_path: str, out_dir: str) -> None:
    spec = _load(spec_path)
    fix = _load(fix_path)
    enabled = spec["paths"]["/v1/webhook_endpoints"]["post"]["requestBody"]["content"][
        "application/x-www-form-urlencoded"
    ]["schema"]["properties"]["enabled_events"]["items"]["enum"]
    missing = sorted(set(EVENT_TYPES) - set(enabled))
    if missing:
        raise SystemExit(f"event types not in the spec: {missing}")
    subset = {
        "info": {"title": spec["info"]["title"], "version": spec["info"]["version"]},
        "operations": {
            f"{m.upper()} {p}": {
                "params": _params(spec["paths"][p][m], m),
                "nested": _nested(spec["paths"][p][m], m),
            }
            for m, p in OPERATIONS
        },
        "schemas": {
            n: {
                "required": sorted(spec["components"]["schemas"][n].get("required", [])),
                "properties": sorted(spec["components"]["schemas"][n].get("properties", {})),
            }
            for n in SCHEMAS
        },
        "event_types": list(EVENT_TYPES),
    }
    _dump(subset, f"{out_dir}/spec3.selfserve.json")
    resources = {"resources": {n: fix["resources"][n] for n in RESOURCES}}
    _dump(resources, f"{out_dir}/fixtures3.selfserve.json")


if __name__ == "__main__":
    main(*sys.argv[1:4])
