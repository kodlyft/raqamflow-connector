import functools
import json

import frappe
from frappe.rate_limiter import rate_limit

from raqamflow_connector import access, contract, events, operations, reads

READ_LIMIT = 600
WRITE_LIMIT = 300
WINDOW = 60


def guarded(fn):
	@functools.wraps(fn)
	def wrapper(*args, **kwargs):
		kwargs.pop("cmd", None)
		try:
			access.require_contract(kwargs.pop("contract", None))
			return fn(*args, **kwargs)
		except access.Refusal as refusal:
			frappe.local.response.http_status_code = refusal.status
			return {"ok": False, "code": refusal.code, **refusal.detail}

	return wrapper


def parse(value):
	if isinstance(value, str):
		try:
			return json.loads(value)
		except ValueError:
			raise access.Refusal("invalid_payload", 400)
	return value


@frappe.whitelist(methods=["GET", "POST"])
@rate_limit(limit=READ_LIMIT, seconds=WINDOW, user_based=True, ip_based=False)
@guarded
def capabilities():
	rows = access.caller_rows()
	settings = access.settings()
	return {
		"ok": True,
		"instance_id": settings.instance_id,
		"integration_user": frappe.session.user,
		**contract.describe(),
		"compatibility": contract.compatibility(),
		"companies": [access.capability_view(row) for row in rows],
	}


@frappe.whitelist(methods=["GET", "POST"])
@rate_limit(limit=READ_LIMIT, seconds=WINDOW, user_based=True, ip_based=False)
@guarded
def health():
	from frappe.utils.scheduler import is_scheduler_disabled

	rows = access.caller_rows()
	user = frappe.session.user
	pending = frappe.db.count(events.EVENT, {"consumer": user, "status": "Pending"})
	oldest = frappe.db.get_value(
		events.EVENT, {"consumer": user, "status": "Pending"}, "creation", order_by="name asc"
	)
	return {
		"ok": True,
		"connector_version": contract.describe()["connector_version"],
		"compatibility": contract.compatibility(),
		"scheduler_enabled": not is_scheduler_disabled(verbose=False),
		"pending_events": pending,
		"oldest_pending_event": str(oldest) if oldest else None,
		"paused_companies": sorted(r.company for r in rows if r.paused),
		"last_notify_status": next((r.last_notify_status for r in rows if r.last_notify_status), None),
	}


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=WRITE_LIMIT, seconds=WINDOW, user_based=True, ip_based=False)
@guarded
def execute(
	operation_id: str | None = None,
	operation_type: str | None = None,
	company: str | None = None,
	payload: dict | str | None = None,
	correlation_id: str | None = None,
	instance_id: str | None = None,
	grant_id: str | None = None,
):
	return operations.run(
		operation_id, operation_type, company, parse(payload), correlation_id, instance_id, grant_id
	)


@frappe.whitelist(methods=["GET", "POST"])
@rate_limit(limit=READ_LIMIT, seconds=WINDOW, user_based=True, ip_based=False)
@guarded
def operation_status(
	operation_id: str | None = None,
	company: str | None = None,
	instance_id: str | None = None,
	grant_id: str | None = None,
):
	return operations.status(operation_id, company, instance_id, grant_id)


@frappe.whitelist(methods=["GET", "POST"])
@rate_limit(limit=READ_LIMIT, seconds=WINDOW, user_based=True, ip_based=False)
@guarded
def document_status(doctype: str | None = None, name: str | None = None, company: str | None = None):
	return reads.document_status(doctype, name, company)


@frappe.whitelist(methods=["GET", "POST"])
@rate_limit(limit=READ_LIMIT, seconds=WINDOW, user_based=True, ip_based=False)
@guarded
def changes(
	doctype: str | None = None,
	company: str | None = None,
	after_modified: str | None = None,
	after_name: str | None = None,
	limit: int | str | None = None,
	mode: str | None = None,
):
	return reads.changes(doctype, company, after_modified, after_name, limit, mode)


@frappe.whitelist(methods=["GET", "POST"])
@rate_limit(limit=READ_LIMIT, seconds=WINDOW, user_based=True, ip_based=False)
@guarded
def outstanding(
	company: str | None = None,
	party_type: str | None = None,
	party: str | None = None,
	limit: int | str | None = None,
):
	return reads.outstanding(company, party_type, party, limit)


@frappe.whitelist(methods=["GET", "POST"])
@rate_limit(limit=READ_LIMIT, seconds=WINDOW, user_based=True, ip_based=False)
@guarded
def pull_events(company: str | None = None, limit: int | str | None = None):
	return events.pull(company, limit)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=WRITE_LIMIT, seconds=WINDOW, user_based=True, ip_based=False)
@guarded
def ack_events(company: str | None = None, event_ids: list | str | None = None):
	return events.ack(company, parse(event_ids) if event_ids is not None else [])


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=WINDOW, user_based=True, ip_based=False)
@guarded
def register_notify(company: str | None = None, url: str | None = None):
	return events.register_notify(company, url)


@frappe.whitelist(methods=["GET", "POST"])
@rate_limit(limit=READ_LIMIT, seconds=WINDOW, user_based=True, ip_based=False)
@guarded
def search(
	doctype: str | None = None,
	company: str | None = None,
	text: str | None = None,
	start: int | str | None = None,
	limit: int | str | None = None,
	filters: dict | str | None = None,
):
	return reads.search(doctype, company, text, start, limit, parse(filters) if filters else None)


@frappe.whitelist(methods=["GET", "POST"])
@rate_limit(limit=READ_LIMIT, seconds=WINDOW, user_based=True, ip_based=False)
@guarded
def lookup(doctype: str | None = None, company: str | None = None, names: list | str | None = None):
	return reads.lookup(doctype, company, parse(names) if names is not None else None)


@frappe.whitelist(methods=["GET", "POST"])
@rate_limit(limit=READ_LIMIT, seconds=WINDOW, user_based=True, ip_based=False)
@guarded
def report(company: str | None = None, name: str | None = None, filters: dict | str | None = None):
	return reads.report(company, name, parse(filters))
