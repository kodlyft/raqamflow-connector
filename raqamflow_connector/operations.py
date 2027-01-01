import hashlib
import json
import re

import frappe
from frappe.utils import now_datetime, strip_html

from raqamflow_connector import access, contract, documents

OPERATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{7,139}$")
RECEIPT = "RaqamFlow Operation"
SAVEPOINT = "raqamflow_operation"


def fingerprint(operation_type: str, company: str, payload: dict) -> str:
	canonical = json.dumps(
		{"type": operation_type, "company": company, "payload": payload},
		sort_keys=True,
		separators=(",", ":"),
		default=str,
		ensure_ascii=False,
	)
	return hashlib.sha256(canonical.encode()).hexdigest()


def scope_key(grant: str, operation_id: str) -> str:
	return hashlib.sha256(f"grant\n{grant}\n{operation_id}".encode()).hexdigest()[:40]


def legacy_key(user: str, operation_id: str) -> str:
	return hashlib.sha256(f"{user}\n{operation_id}".encode()).hexdigest()[:40]


def receipt_fields():
	return [
		"name",
		"operation_id",
		"operation_type",
		"company",
		"payload_fingerprint",
		"result_doctype",
		"result_name",
		"committed_at",
		"correlation_id",
		"integration_user",
	]


def view(receipt, replayed: bool) -> dict:
	result = {
		"ok": True,
		"instance_id": access.settings().instance_id,
		"operation_id": receipt.operation_id,
		"operation_type": receipt.operation_type,
		"company": receipt.company,
		"replayed": replayed,
		"committed_at": str(receipt.committed_at) if receipt.committed_at else None,
	}
	if not receipt.result_name:
		result.update(ok=False, code="outcome_incomplete", status="review")
		return result
	result["status"] = "committed"
	result["document"] = documents.summary(receipt.result_doctype, receipt.result_name)
	return result


def replay(receipt, digest: str) -> dict:
	if receipt.payload_fingerprint != digest:
		raise access.Refusal("operation_id_reused", 409, operation_id=receipt.operation_id)
	return view(receipt, replayed=True)


def read(key: str, lock: bool = False):
	if not lock:
		return frappe.db.get_value(RECEIPT, key, receipt_fields(), as_dict=True)
	columns = ", ".join(f"`{field}`" for field in receipt_fields())
	rows = frappe.db.sql(  # nosemgrep
		f"select {columns} from `tab{RECEIPT}` where name=%s lock in share mode",
		key,
		as_dict=True,
	)
	return rows[0] if rows else None


def find(row, operation_id: str, lock: bool = False):
	receipt = read(scope_key(access.grant_id(row), operation_id), lock)
	if receipt:
		return receipt
	legacy = read(legacy_key(frappe.session.user, operation_id), lock)
	if legacy and legacy.company == row.company and legacy.integration_user == frappe.session.user:
		return legacy
	return None


def with_grant(result: dict, row) -> dict:
	result["grant_id"] = access.grant_id(row)
	return result


def status(operation_id: str, company=None, instance_id=None, grant_id=None) -> dict:
	if not isinstance(operation_id, str) or not OPERATION_ID.match(operation_id):
		raise access.Refusal("invalid_operation_id", 400)
	row = access.company_row(company)
	access.require_destination(row, instance_id, grant_id)
	receipt = find(row, operation_id)
	if not receipt:
		return with_grant(
			{
				"ok": True,
				"instance_id": access.settings().instance_id,
				"operation_id": operation_id,
				"status": "not_committed",
			},
			row,
		)
	return with_grant(view(receipt, replayed=True), row)


def classify(exc: Exception) -> access.Refusal:
	detail = strip_html(str(exc) or "")[:500]
	if isinstance(exc, frappe.PermissionError):
		return access.Refusal("permission_denied", 403, detail=detail)
	if isinstance(exc, frappe.MandatoryError):
		return access.Refusal("missing_value", 422, detail=detail)
	if isinstance(exc, frappe.LinkValidationError):
		return access.Refusal("invalid_link", 422, detail=detail)
	if isinstance(exc, frappe.ValidationError):
		return access.Refusal("rejected_by_erpnext", 422, detail=detail)
	frappe.log_error(title="RaqamFlow Connector operation failed")
	return access.Refusal("internal_error", 500)


def run(
	operation_id, operation_type, company, payload, correlation_id=None, instance_id=None, grant_id=None
) -> dict:
	if not isinstance(operation_id, str) or not OPERATION_ID.match(operation_id):
		raise access.Refusal("invalid_operation_id", 400)
	spec = contract.WRITE_OPERATIONS.get(operation_type)
	if not spec or operation_type not in documents.HANDLERS:
		raise access.Refusal("unsupported_operation", 400)
	if not isinstance(payload, dict):
		raise access.Refusal("invalid_payload", 400)
	if correlation_id is not None and (not isinstance(correlation_id, str) or len(correlation_id) > 140):
		raise access.Refusal("invalid_correlation_id", 400)
	access.require_compatible()
	row = access.company_row(company, spec["flag"], write=True)
	if not instance_id or not grant_id:
		raise access.Refusal("destination_required", 400)
	access.require_destination(row, instance_id, grant_id)
	user = frappe.session.user
	digest = fingerprint(operation_type, company, payload)
	key = scope_key(access.grant_id(row), operation_id)

	existing = find(row, operation_id)
	if existing:
		return with_grant(replay(existing, digest), row)
	require_shared_refs(row, operation_type, payload)

	frappe.db.savepoint(SAVEPOINT)
	receipt = frappe.get_doc(
		{
			"doctype": RECEIPT,
			"operation_id": operation_id,
			"integration_user": user,
			"company": company,
			"operation_type": operation_type,
			"payload_fingerprint": digest,
			"correlation_id": correlation_id,
			"scope_key": key,
		}
	)
	receipt.name = key
	try:
		receipt.db_insert()
	except frappe.DuplicateEntryError, frappe.UniqueValidationError:
		frappe.db.rollback(save_point=SAVEPOINT)
		winner = find(row, operation_id, lock=True)
		if not winner:
			raise access.Refusal("operation_in_progress", 409)
		return with_grant(replay(winner, digest), row)

	frappe.flags.raqamflow_operation_id = operation_id
	try:
		doc = documents.HANDLERS[operation_type](company, payload, row)
	except access.Refusal:
		frappe.db.rollback(save_point=SAVEPOINT)
		frappe.local.message_log = []
		raise
	except Exception as exc:
		frappe.db.rollback(save_point=SAVEPOINT)
		frappe.local.message_log = []
		raise classify(exc)
	finally:
		frappe.flags.raqamflow_operation_id = None

	frappe.db.set_value(
		RECEIPT,
		receipt.name,
		{"result_doctype": doc.doctype, "result_name": doc.name, "committed_at": now_datetime()},
		update_modified=False,
	)
	frappe.local.message_log = []
	committed = read(key)
	if not committed or committed.result_name != doc.name:
		frappe.db.rollback(save_point=SAVEPOINT)
		raise access.Refusal("internal_error", 500)
	return with_grant(view(committed, replayed=False), row)


def require_shared_refs(row, operation_type, payload):
	"""Customers, suppliers and items a write names must be inside the grant's approved sharing scope."""
	if payload.get("customer"):
		access.require_shared(row, "Customer", [payload["customer"]])
	if payload.get("supplier"):
		access.require_shared(row, "Supplier", [payload["supplier"]])
	if operation_type in ("payment_entry.receive", "payment_entry.pay") and payload.get("party"):
		access.require_shared(
			row, "Customer" if operation_type == "payment_entry.receive" else "Supplier", [payload["party"]]
		)
	codes = [i.get("item_code") for i in payload.get("items") or [] if isinstance(i, dict)]
	codes += [
		i.get("item_code") for i in payload.get("lines") or [] if isinstance(i, dict) and i.get("item_code")
	]
	if codes:
		access.require_shared(row, "Item", codes)
