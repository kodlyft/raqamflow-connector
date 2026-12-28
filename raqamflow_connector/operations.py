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


def scope_key(user: str, operation_id: str) -> str:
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
	]


def view(receipt, replayed: bool) -> dict:
	result = {
		"ok": True,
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


def find(user: str, operation_id: str, lock: bool = False):
	if not lock:
		return frappe.db.get_value(RECEIPT, scope_key(user, operation_id), receipt_fields(), as_dict=True)
	columns = ", ".join(f"`{field}`" for field in receipt_fields())
	rows = frappe.db.sql(
		f"select {columns} from `tab{RECEIPT}` where name=%s lock in share mode",
		scope_key(user, operation_id),
		as_dict=True,
	)
	return rows[0] if rows else None


def status(operation_id: str) -> dict:
	if not isinstance(operation_id, str) or not OPERATION_ID.match(operation_id):
		raise access.Refusal("invalid_operation_id", 400)
	access.caller_rows()
	receipt = find(frappe.session.user, operation_id)
	if not receipt:
		return {"ok": True, "operation_id": operation_id, "status": "not_committed"}
	access.company_row(receipt.company)
	return view(receipt, replayed=True)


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


def run(operation_id, operation_type, company, payload, correlation_id=None) -> dict:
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
	user = frappe.session.user
	digest = fingerprint(operation_type, company, payload)

	existing = find(user, operation_id)
	if existing:
		return replay(existing, digest)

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
			"scope_key": scope_key(user, operation_id),
		}
	)
	receipt.name = scope_key(user, operation_id)
	try:
		receipt.db_insert()
	except frappe.DuplicateEntryError, frappe.UniqueValidationError:
		frappe.db.rollback(save_point=SAVEPOINT)
		winner = find(user, operation_id, lock=True)
		if not winner:
			raise access.Refusal("operation_in_progress", 409)
		return replay(winner, digest)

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
	committed = find(user, operation_id)
	if not committed or committed.result_name != doc.name:
		frappe.db.rollback(save_point=SAVEPOINT)
		raise access.Refusal("internal_error", 500)
	return view(committed, replayed=False)
