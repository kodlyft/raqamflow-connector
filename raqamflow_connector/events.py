import hashlib
import hmac
import json
import secrets
import time
import uuid

import frappe
from frappe.utils import add_days, cint, now_datetime

from raqamflow_connector import access, contract, egress

EVENT = "RaqamFlow Event"
MAX_PULL = 200
MAX_ACK = 500

TRANSACTION_FIELDS = {
	"Sales Order": ["status", "grand_total", "per_delivered", "per_billed"],
	"Delivery Note": ["status", "grand_total", "per_billed", "is_return", "return_against"],
	"Sales Invoice": ["status", "grand_total", "outstanding_amount", "is_return", "return_against", "is_pos"],
	"Payment Entry": ["payment_type", "party_type", "party", "paid_amount", "unallocated_amount"],
	"Purchase Order": ["status", "grand_total", "per_received", "per_billed"],
	"Purchase Receipt": ["status", "grand_total", "per_billed", "is_return", "return_against"],
	"Purchase Invoice": ["status", "grand_total", "outstanding_amount", "is_return", "return_against"],
	"Journal Entry": ["voucher_type", "total_debit", "total_credit", "cheque_no"],
}
MASTER_FIELDS = {
	"Item": [
		"item_name",
		"item_group",
		"stock_uom",
		"disabled",
		"is_stock_item",
		"has_variants",
		"variant_of",
	],
	"Customer": ["customer_name", "customer_group", "disabled"],
	"Supplier": ["supplier_name", "supplier_group", "disabled"],
	"Warehouse": ["warehouse_name", "is_group", "disabled", "company"],
	"Item Price": [
		"item_code",
		"price_list",
		"price_list_rate",
		"currency",
		"uom",
		"valid_from",
		"valid_upto",
	],
}


def enabled_rows():
	doc = access.settings()
	if not doc.enabled:
		return []
	return [row for row in doc.access if row.enabled]


def shares(row, doc) -> bool:
	"""Whether a site-wide record falls inside the grant's approved sharing scope."""
	doctype, name = doc.doctype, doc.name
	if doctype in access.BY_ITEM:
		doctype, name = "Item", doc.get(access.BY_ITEM[doctype])
	if doctype not in access.SHARED:
		return True
	try:
		return name in access.allowed(row, doctype, [name])
	except access.Refusal:
		return False


def record(doc, event_type: str):
	if frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_uninstall:
		return
	rows = enabled_rows()
	if not rows:
		return
	company = doc.get("company") if doc.meta.has_field("company") else None
	if company:
		targets = [row for row in rows if row.company == company]
	else:
		targets = [row for row in rows if row.allow_master_read and shares(row, doc)]
	if not targets:
		return
	fields = TRANSACTION_FIELDS.get(doc.doctype) or MASTER_FIELDS.get(doc.doctype) or []
	data = {
		"docstatus": doc.docstatus,
		"modified": str(doc.modified),
		"scope": "company" if company else "site",
	}
	for field in fields:
		value = doc.get(field)
		data[field] = value if isinstance(value, (int, float, str, type(None))) else str(value)
	if frappe.flags.raqamflow_renamed_from:
		data["renamed_from"] = frappe.flags.raqamflow_renamed_from
	origin = frappe.flags.raqamflow_operation_id
	for row in sorted(targets, key=lambda r: r.company):
		event = frappe.get_doc(
			{
				"doctype": EVENT,
				"event_id": str(uuid.uuid4()),
				"consumer": row.integration_user,
				"company": row.company,
				"event_type": event_type,
				"event_version": contract.EVENT_VERSION,
				"reference_doctype": doc.doctype,
				"reference_name": doc.name,
				"origin_operation": origin if company else None,
				"status": "Pending",
				"data": json.dumps(data, sort_keys=True, default=str),
			}
		)
		event.db_insert()
	frappe.db.after_commit.add(schedule_notify)


def on_submit(doc, method=None):
	record(doc, frappe.scrub(doc.doctype) + ".submitted")


def on_cancel(doc, method=None):
	if doc.doctype == "Journal Entry":
		from raqamflow_connector.documents import release_claims

		release_claims(doc)
	record(doc, frappe.scrub(doc.doctype) + ".cancelled")


def on_update_after_submit(doc, method=None):
	record(doc, frappe.scrub(doc.doctype) + ".updated")


def on_master_update(doc, method=None):
	record(doc, frappe.scrub(doc.doctype) + ".updated")


def on_master_trash(doc, method=None):
	record(doc, frappe.scrub(doc.doctype) + ".deleted")


def on_master_rename(doc, method=None, old=None, new=None, merge=False):
	frappe.flags.raqamflow_renamed_from = old
	try:
		record(doc, frappe.scrub(doc.doctype) + ".renamed")
	finally:
		frappe.flags.raqamflow_renamed_from = None


def schedule_notify():
	frappe.enqueue(
		"raqamflow_connector.events.notify_all",
		queue="short",
		job_id="raqamflow_connector_notify",
		deduplicate=True,
		enqueue_after_commit=False,
	)


def pull(company=None, limit=MAX_PULL) -> dict:
	row = access.company_row(company)
	limit = max(1, min(cint(limit) or MAX_PULL, MAX_PULL))
	events = frappe.get_all(
		EVENT,
		filters={"consumer": frappe.session.user, "company": row.company, "status": "Pending"},
		fields=[
			"name",
			"event_id",
			"event_type",
			"event_version",
			"company",
			"reference_doctype",
			"reference_name",
			"origin_operation",
			"data",
			"creation",
		],
		order_by="name asc",
		limit=limit + 1,
		ignore_permissions=True,
	)
	more = len(events) > limit
	result = []
	for event in events[:limit]:
		data = json.loads(event.data or "{}")
		result.append(
			{
				"sequence": cint(event.name),
				"event_id": event.event_id,
				"type": event.event_type,
				"version": event.event_version,
				"company": event.company,
				"scope": data.pop("scope", "company"),
				"doctype": event.reference_doctype,
				"name": event.reference_name,
				"origin_operation": event.origin_operation,
				"data": data,
				"created": str(event.creation),
			}
		)
	return {
		"ok": True,
		"instance_id": access.settings().instance_id,
		"grant_id": access.grant_id(row),
		"company": row.company,
		"events": result,
		"more": more,
	}


def ack(company, event_ids) -> dict:
	row = access.company_row(company)
	if isinstance(event_ids, str):
		event_ids = json.loads(event_ids)
	if (
		not isinstance(event_ids, list)
		or len(event_ids) > MAX_ACK
		or not all(isinstance(e, str) for e in event_ids)
	):
		raise access.Refusal("invalid_event_ids", 400, limit=MAX_ACK)
	if not event_ids:
		return {"ok": True, "acknowledged": 0}
	event = frappe.qb.DocType(EVENT)
	(
		frappe.qb.update(event)
		.set(event.status, "Acknowledged")
		.set(event.acknowledged_at, now_datetime())
		.where(event.consumer == frappe.session.user)
		.where(event.company == row.company)
		.where(event.event_id.isin(event_ids))
		.where(event.status == "Pending")
	).run()
	return {"ok": True, "acknowledged": len(event_ids)}


def register_notify(company=None, url=None) -> dict:
	row = access.company_row(company)
	if not row.notify_url:
		raise access.Refusal("notify_not_approved", 403)
	if url != row.notify_url:
		raise access.Refusal("notify_url_not_approved", 403)
	try:
		egress.check_url(row.notify_url)
	except egress.Blocked as blocked:
		raise access.Refusal("invalid_notify_url", 400, reason=blocked.reason)
	secret = secrets.token_urlsafe(32)
	settings = frappe.get_doc(access.SETTINGS)
	for target in settings.access:
		if target.name == row.name:
			target.notify_secret = secret
	settings.flags.ignore_permissions = True
	frappe.flags.raqamflow_connector_internal = True
	try:
		settings.save()
	finally:
		frappe.flags.raqamflow_connector_internal = False
	return {"ok": True, "secret": secret, "company": row.company, "grant_id": access.grant_id(row)}


def sign(secret: str, timestamp: str, body: bytes) -> str:
	return hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def notify_all():
	settings = frappe.get_doc(access.SETTINGS)
	if not settings.enabled:
		return
	for row in settings.access:
		if not row.enabled or row.paused or not row.notify_url:
			continue
		pending = frappe.db.count(
			EVENT, {"consumer": row.integration_user, "company": row.company, "status": "Pending"}
		)
		if not pending:
			continue
		secret = row.get_password("notify_secret", raise_exception=False)
		if not secret:
			continue
		body = json.dumps(
			{
				"type": "events_pending",
				"instance_id": settings.instance_id,
				"company": row.company,
				"pending": pending,
				"notification_id": str(uuid.uuid4()),
			},
			sort_keys=True,
		).encode()
		timestamp = str(int(time.time()))
		try:
			status = egress.post(
				row.notify_url,
				body,
				{
					"Content-Type": "application/json",
					"X-RaqamFlow-Connector-Timestamp": timestamp,
					"X-RaqamFlow-Connector-Signature": sign(secret, timestamp, body),
				},
			)
			outcome = f"{status} at {now_datetime()}"
		except egress.Blocked as blocked:
			outcome = f"blocked:{blocked.reason} at {now_datetime()}"
		frappe.db.set_value(
			"RaqamFlow Connector Access", row.name, "last_notify_status", outcome[:140], update_modified=False
		)
	access.clear_cache()


def purge_acknowledged():
	settings = access.settings()
	days = cint(settings.event_retention_days) or 30
	frappe.db.delete(
		EVENT, {"status": "Acknowledged", "acknowledged_at": ["<", add_days(now_datetime(), -days)]}
	)
