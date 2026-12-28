import frappe

from raqamflow_connector import contract

SETTINGS = "RaqamFlow Connector Settings"
PRIVILEGED_ROLES = ("System Manager", "Administrator")


class Refusal(Exception):
	def __init__(self, code: str, status: int = 403, **detail):
		super().__init__(code)
		self.code = code
		self.status = status
		self.detail = detail


def clear_cache():
	frappe.clear_document_cache(SETTINGS, SETTINGS)


def settings():
	return frappe.get_cached_doc(SETTINGS)


def rows_for(user: str) -> list:
	doc = settings()
	if not doc.enabled:
		return []
	return [row for row in doc.access if row.integration_user == user and row.enabled]


def caller_rows() -> list:
	user = frappe.session.user
	if user in ("Guest", "Administrator"):
		raise Refusal("not_integration_user", 401)
	doc = settings()
	if not doc.enabled:
		raise Refusal("connector_disabled", 503)
	rows = rows_for(user)
	if not rows:
		raise Refusal("not_integration_user", 403)
	if set(frappe.get_roles(user)) & set(PRIVILEGED_ROLES):
		raise Refusal("privileged_integration_user", 403)
	return rows


def grant_id(row) -> str:
	return row.name


def require_destination(row, instance_id=None, grant=None):
	if instance_id is not None and instance_id != settings().instance_id:
		raise Refusal("destination_mismatch", 409, field="instance_id")
	if grant is not None and grant != grant_id(row):
		raise Refusal("destination_mismatch", 409, field="grant_id")


def require_contract(version: str | None):
	if version is not None and str(version) not in contract.CONTRACT_VERSIONS:
		raise Refusal("unsupported_contract", 400, supported=list(contract.CONTRACT_VERSIONS))


def require_compatible():
	state = contract.compatibility()
	if not state["compatible"]:
		raise Refusal("connector_incompatible", 409, problems=state["problems"])


def company_row(company: str | None, flag: str | None = None, write: bool = False):
	if not company or not isinstance(company, str):
		raise Refusal("company_required", 400)
	rows = caller_rows()
	row = next((r for r in rows if r.company == company), None)
	if row is None:
		raise Refusal("company_not_granted", 403)
	if not frappe.db.exists("Company", company):
		raise Refusal("company_not_granted", 403)
	if not frappe.has_permission("Company", "read", doc=company):
		raise Refusal("company_not_permitted", 403)
	if write and row.paused:
		raise Refusal("paused", 423)
	if flag and not row.get(flag):
		raise Refusal("capability_not_granted", 403, capability=flag)
	return row


def capability_view(row) -> dict:
	compatible = contract.compatibility()["compatible"]
	reads = {name: bool(row.get(flag)) for name, flag in contract.READ_CAPABILITIES.items()}
	writes = {}
	for op, spec in contract.WRITE_OPERATIONS.items():
		granted = bool(row.get(spec["flag"]))
		if spec["doctype"]:
			permitted = all(frappe.has_permission(spec["doctype"], ptype) for ptype in spec["ptypes"])
		else:
			permitted = any(frappe.has_permission(dt, "cancel") for dt in contract.CANCELLABLE_DOCTYPES)
		from raqamflow_connector.documents import needs_approval

		writes[op] = {
			"requires_approval": bool(spec["doctype"]) and needs_approval(spec["doctype"]),
			"granted": granted,
			"permitted": permitted,
			"available": granted and permitted and compatible and not row.paused,
		}
	return {
		"company": row.company,
		"grant_id": grant_id(row),
		"paused": bool(row.paused),
		"reads": reads,
		"writes": writes,
	}
