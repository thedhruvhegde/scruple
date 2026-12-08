"""Make a Stripe account's catalogue match `scruple.billing.catalog`, idempotently.

    scrumple billing catalog sync --dry-run    # read Stripe, print the plan, change nothing
    scrumple billing catalog sync              # apply it

What is compared and what a difference does:

- meters, by `event_name`: missing -> create. A meter's aggregation and payload keys
  cannot be edited in Stripe; a different one is a conflict to resolve by hand.
- products, by the id the catalogue chooses (`scrumple_startup`, ...): missing ->
  create; a different name, description, metadata or an archived product -> update.
- prices, by `lookup_key`: missing -> create. Stripe prices are immutable in amount,
  so a different amount, interval, tiers, meter or product -> a new price that takes
  over the lookup key (`transfer_lookup_key`) and the old one archived ("replace").
  A different nickname or metadata only -> update in place. Subscriptions already on
  the old price keep it until they are migrated; new Checkout sessions use the new one.
- the design-partner coupon, by id: missing -> create. A coupon's discount cannot be
  edited; a different one is a conflict (create a new coupon id in the catalogue).

A second run after a successful one plans only `ok` actions. Every create carries an
`Idempotency-Key` derived from what it creates, so a run retried after a network
failure does not create twice (within Stripe's 24-hour idempotency window).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from scruple.billing.catalog import (
    COUPONS,
    CURRENCY,
    METERS,
    PRICES,
    PRODUCTS,
    CouponSpec,
    MeterSpec,
    PriceSpec,
    ProductSpec,
)
from scruple.billing.stripe import (
    BillingError,
    FormValue,
    StripeBillingAPIError,
    StripeBillingClient,
    encode_form,
)

Kind = Literal["create", "update", "replace", "ok", "conflict"]
LIST_BYTES = 2 * 1024 * 1024
NEW_METER = "<new meter>"


@dataclass(frozen=True)
class Action:
    kind: Kind
    object: Literal["meter", "product", "price", "coupon"]
    key: str
    changes: tuple[str, ...] = ()
    stripe_id: str | None = None  # the existing object's id, if any

    def line(self) -> str:
        what = f"{self.kind:8} {self.object:7} {self.key}"
        return f"{what}: {'; '.join(self.changes)}" if self.changes else what


@dataclass
class SyncReport:
    dry_run: bool
    livemode: bool
    actions: list[Action] = field(default_factory=list)
    created: dict[str, str] = field(default_factory=dict)  # key -> new Stripe id

    @property
    def pending(self) -> list[Action]:
        return [a for a in self.actions if a.kind not in ("ok", "conflict")]

    @property
    def conflicts(self) -> list[Action]:
        return [a for a in self.actions if a.kind == "conflict"]

    def as_json(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "livemode": self.livemode,
            "actions": [
                {"kind": a.kind, "object": a.object, "key": a.key, "changes": list(a.changes)}
                for a in self.actions
            ],
            "created": dict(sorted(self.created.items())),
        }


def _idem(kind: str, payload: list[tuple[str, str]]) -> str:
    raw = json.dumps([kind, payload], sort_keys=True).encode()
    return "scrumple-sync-" + hashlib.sha256(raw).hexdigest()[:40]


def _missing(e: StripeBillingAPIError) -> bool:
    return e.status == 404


def list_all(
    client: StripeBillingClient, path: str, params: dict[str, FormValue]
) -> Iterator[dict[str, Any]]:
    """Every object of a Stripe list endpoint, following `has_more`."""
    after: str | None = None
    for _ in range(1_000):
        page = client.request(
            "GET",
            path,
            encode_form({**params, "limit": 100, "starting_after": after}),
            max_bytes=LIST_BYTES,
        )
        data = page.get("data")
        if not isinstance(data, list):
            raise BillingError(f"{path}: list response without data")
        for obj in data:
            if isinstance(obj, dict):
                yield obj
        if not page.get("has_more") or not data:
            return
        last = data[-1]
        after = last.get("id") if isinstance(last, dict) else None
        if not isinstance(after, str):
            return
    raise BillingError(f"{path}: too many pages")


# --- wanted state, as Stripe form fields ----------------------------------------------


def meter_form(m: MeterSpec) -> dict[str, FormValue]:
    return {
        "display_name": m.display_name,
        "event_name": m.event_name,
        "default_aggregation": {"formula": "sum"},
        "customer_mapping": {"type": "by_id", "event_payload_key": m.customer_key},
        "value_settings": {"event_payload_key": m.value_key},
    }


def product_form(p: ProductSpec) -> dict[str, FormValue]:
    return {"name": p.name, "description": p.description, "metadata": dict(p.metadata)}


def price_form(p: PriceSpec, meter_id: str | None) -> dict[str, FormValue]:
    recurring: dict[str, FormValue] = {
        "interval": p.interval,
        "usage_type": "metered" if p.metered else "licensed",
    }
    if p.metered:
        recurring["meter"] = meter_id
    form: dict[str, FormValue] = {
        "product": p.product,
        "currency": CURRENCY,
        "nickname": p.nickname,
        "lookup_key": p.lookup_key,
        "recurring": recurring,
        "metadata": {**p.metadata, "scrumple_lookup_key": p.lookup_key},
    }
    if p.tiers:
        form["billing_scheme"] = "tiered"
        form["tiers_mode"] = "graduated"
        form["tiers"] = [
            {
                "up_to": "inf" if t.up_to is None else t.up_to,
                "unit_amount_decimal": _dec(t.unit_cents),
            }
            for t in p.tiers
        ]
    else:
        form["unit_amount"] = p.unit_amount
    return form


def coupon_form(c: CouponSpec) -> dict[str, FormValue]:
    return {
        "id": c.id,
        "name": c.name,
        "percent_off": _dec(c.percent_off),
        "duration": "repeating",
        "duration_in_months": c.duration_in_months,
        "applies_to": {"products": list(c.applies_to_products)},
    }


def _dec(d: Decimal) -> str:
    """A Decimal as Stripe writes it: no exponent, no trailing zeros ("0.5", "1")."""
    s = format(d.normalize(), "f")
    return s


def _num(v: object) -> Decimal | None:
    if v is None:
        return None
    try:
        return Decimal(str(v))
    except ArithmeticError:
        return None


# --- comparing ----------------------------------------------------------------------


def _meter_diff(m: MeterSpec, got: dict[str, Any]) -> list[str]:
    out = []
    agg = (got.get("default_aggregation") or {}).get("formula")
    if agg != "sum":
        out.append(f"aggregation is {agg}, want sum")
    cust = (got.get("customer_mapping") or {}).get("event_payload_key")
    if cust != m.customer_key:
        out.append(f"customer key is {cust}, want {m.customer_key}")
    val = (got.get("value_settings") or {}).get("event_payload_key")
    if val != m.value_key:
        out.append(f"value key is {val}, want {m.value_key}")
    return out


def _product_diff(p: ProductSpec, got: dict[str, Any]) -> list[str]:
    out = []
    if got.get("name") != p.name:
        out.append("name")
    if (got.get("description") or "") != p.description:
        out.append("description")
    meta = got.get("metadata") or {}
    if any(meta.get(k) != v for k, v in p.metadata.items()):
        out.append("metadata")
    if got.get("active") is not True:
        out.append("reactivate")
    return out


def _tiers_of(got: dict[str, Any]) -> list[tuple[int | None, Decimal]]:
    out = []
    for t in got.get("tiers") or []:
        unit = _num(t.get("unit_amount_decimal"))
        if unit is None:
            unit = _num(t.get("unit_amount")) or Decimal(0)
        out.append((t.get("up_to"), unit))
    return out


def _price_diff(p: PriceSpec, got: dict[str, Any], meter_id: str | None) -> tuple[list[str], bool]:
    """(differences, whether any needs a new price)."""
    hard: list[str] = []
    rec = got.get("recurring") or {}
    if got.get("product") != p.product:
        hard.append(f"product {got.get('product')} -> {p.product}")
    if (got.get("currency") or "").lower() != CURRENCY:
        hard.append("currency")
    if rec.get("interval") != p.interval or rec.get("interval_count", 1) != 1:
        hard.append(f"interval {rec.get('interval')} -> {p.interval}")
    usage = "metered" if p.metered else "licensed"
    if rec.get("usage_type") != usage:
        hard.append(f"usage {rec.get('usage_type')} -> {usage}")
    if p.metered and rec.get("meter") != meter_id:
        hard.append(f"meter {rec.get('meter')} -> {meter_id}")
    if p.tiers:
        want = [(t.up_to, t.unit_cents) for t in p.tiers]
        if got.get("billing_scheme") != "tiered" or got.get("tiers_mode") != "graduated":
            hard.append("billing scheme -> tiered graduated")
        elif _tiers_of(got) != want:
            hard.append("tiers")
    elif got.get("unit_amount") != p.unit_amount:
        hard.append(f"amount {got.get('unit_amount')} -> {p.unit_amount}")
    soft: list[str] = []
    if got.get("active") is not True:
        hard.append("archived")
    if got.get("nickname") != p.nickname:
        soft.append("nickname")
    meta = got.get("metadata") or {}
    if any(meta.get(k) != v for k, v in p.metadata.items()):
        soft.append("metadata")
    return hard + soft, bool(hard)


def _coupon_diff(c: CouponSpec, got: dict[str, Any]) -> list[str]:
    out = []
    if _num(got.get("percent_off")) != c.percent_off:
        out.append(f"percent_off {got.get('percent_off')} != {_dec(c.percent_off)}")
    if got.get("duration") != "repeating" or got.get("duration_in_months") != (
        c.duration_in_months
    ):
        out.append(
            f"duration {got.get('duration')}/{got.get('duration_in_months')} != "
            f"repeating/{c.duration_in_months}"
        )
    if got.get("valid") is False:
        out.append("no longer valid")
    return out


# --- plan and apply -----------------------------------------------------------------


def _get_or_none(client: StripeBillingClient, path: str) -> dict[str, Any] | None:
    try:
        return client.request("GET", path)
    except StripeBillingAPIError as e:
        if _missing(e):
            return None
        raise


def sync_catalog(client: StripeBillingClient, *, dry_run: bool) -> SyncReport:
    """Read the account, plan every change, and (unless `dry_run`) apply them in order:
    meters, products, prices, coupons. Conflicts are reported, never forced."""
    report = SyncReport(dry_run=dry_run, livemode=client.livemode)

    # Meters first: a metered price names its meter by id.
    meters = {
        m.get("event_name"): m
        for m in list_all(client, "/v1/billing/meters", {"status": "active"})
        if isinstance(m.get("event_name"), str)
    }
    meter_ids: dict[str, str] = {}
    for spec in METERS:
        got = meters.get(spec.event_name)
        if got is None:
            report.actions.append(Action("create", "meter", spec.event_name))
            if dry_run:
                meter_ids[spec.event_name] = NEW_METER
                continue
            form = encode_form(meter_form(spec))
            made = client.request(
                "POST", "/v1/billing/meters", form, idempotency_key=_idem("meter", form)
            )
            meter_ids[spec.event_name] = str(made["id"])
            report.created[f"meter:{spec.event_name}"] = str(made["id"])
            continue
        meter_ids[spec.event_name] = str(got["id"])
        diff = _meter_diff(spec, got)
        kind: Kind = "conflict" if diff else "ok"
        report.actions.append(Action(kind, "meter", spec.event_name, tuple(diff), str(got["id"])))

    for prod in PRODUCTS:
        got = _get_or_none(client, f"/v1/products/{prod.id}")
        if got is None:
            report.actions.append(Action("create", "product", prod.id))
            if not dry_run:
                form = encode_form({"id": prod.id, **product_form(prod)})
                client.request("POST", "/v1/products", form, idempotency_key=_idem("product", form))
                report.created[f"product:{prod.id}"] = prod.id
            continue
        diff = _product_diff(prod, got)
        if not diff:
            report.actions.append(Action("ok", "product", prod.id, (), prod.id))
            continue
        report.actions.append(Action("update", "product", prod.id, tuple(diff), prod.id))
        if not dry_run:
            form = encode_form({**product_form(prod), "active": True})
            client.request("POST", f"/v1/products/{prod.id}", form)

    existing = {
        p.get("lookup_key"): p
        for p in list_all(
            client,
            "/v1/prices",
            {"lookup_keys": [p.lookup_key for p in PRICES], "expand": ["data.tiers"]},
        )
    }
    for price in PRICES:
        meter_id = meter_ids.get(price.meter) if price.meter else None
        got = existing.get(price.lookup_key)
        form_spec = price_form(price, meter_id)
        if got is None:
            report.actions.append(Action("create", "price", price.lookup_key))
            if not dry_run:
                form = encode_form(form_spec)
                made = client.request(
                    "POST", "/v1/prices", form, idempotency_key=_idem("price", form)
                )
                report.created[f"price:{price.lookup_key}"] = str(made["id"])
            continue
        old_id = str(got["id"])
        diff, replace = _price_diff(price, got, meter_id)
        if not diff:
            report.actions.append(Action("ok", "price", price.lookup_key, (), old_id))
            continue
        if replace:
            report.actions.append(Action("replace", "price", price.lookup_key, tuple(diff), old_id))
            if not dry_run:
                form = encode_form({**form_spec, "transfer_lookup_key": True})
                made = client.request(
                    "POST", "/v1/prices", form, idempotency_key=_idem("price", form)
                )
                report.created[f"price:{price.lookup_key}"] = str(made["id"])
                client.request("POST", f"/v1/prices/{old_id}", encode_form({"active": False}))
            continue
        report.actions.append(Action("update", "price", price.lookup_key, tuple(diff), old_id))
        if not dry_run:
            form = encode_form({"nickname": price.nickname, "metadata": form_spec["metadata"]})
            client.request("POST", f"/v1/prices/{old_id}", form)

    for coupon in COUPONS.values():
        got = _get_or_none(client, f"/v1/coupons/{coupon.id}")
        if got is None:
            report.actions.append(Action("create", "coupon", coupon.id))
            if not dry_run:
                form = encode_form(coupon_form(coupon))
                client.request("POST", "/v1/coupons", form, idempotency_key=_idem("coupon", form))
                report.created[f"coupon:{coupon.id}"] = coupon.id
            continue
        diff = _coupon_diff(coupon, got)
        kind = "conflict" if diff else "ok"
        report.actions.append(Action(kind, "coupon", coupon.id, tuple(diff), coupon.id))
    return report


__all__ = [
    "Action",
    "SyncReport",
    "coupon_form",
    "list_all",
    "meter_form",
    "price_form",
    "product_form",
    "sync_catalog",
]
