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
			doctype = spec["doctype"]
			checks = (frappe.has_permission(doctype, ptype) for ptype in spec["ptypes"])  # nosemgrep
			permitted = all(checks)
		else:
			cancellable = contract.CANCELLABLE_DOCTYPES
			checks = (frappe.has_permission(dt, "cancel") for dt in cancellable)  # nosemgrep
			permitted = any(checks)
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


SHARED = {
	"Customer": ("customer_group", "Customer Group"),
	"Supplier": ("supplier_group", "Supplier Group"),
	"Item": ("item_group", "Item Group"),
}
BY_ITEM = {"Item Price": "item_code", "Item Barcode": "parent", "UOM Conversion Detail": "parent"}


def shared_groups(row, doctype) -> list[str] | None:
	"""The approved groups of a shared master for this grant; None means every record is approved."""
	scope = row.get("master_scope") or "Not approved"
	if scope == "All site records":
		return None
	field, group_doctype = SHARED[doctype]
	group = row.get(field) if scope == "Selected groups" else None
	if not group:
		raise Refusal("site_scope_not_approved", 403, doctype=doctype)
	bounds = frappe.db.get_value(group_doctype, group, ["lft", "rgt"], as_dict=True)
	if not bounds:
		raise Refusal("site_scope_not_approved", 403, doctype=doctype)
	return frappe.get_all(
		group_doctype, filters={"lft": [">=", bounds.lft], "rgt": ["<=", bounds.rgt]}, pluck="name"
	)


def shared_filter(row, doctype) -> list:
	if doctype not in SHARED:
		return []
	groups = shared_groups(row, doctype)
	return [] if groups is None else [[SHARED[doctype][0], "in", groups]]


def allowed(row, doctype, names) -> set:
	"""Which of these shared records the grant may read or use."""
	names = sorted({n for n in names if isinstance(n, str)})
	if not names:
		return set()
	groups = shared_groups(row, doctype)
	if groups is None:
		return set(names)
	return set(
		frappe.get_all(
			doctype, filters={"name": ["in", names], SHARED[doctype][0]: ["in", groups]}, pluck="name"
		)
	)


def user_groups(user: str, doctype: str) -> list[str] | None:
	"""Union of the approved groups across the user's enabled grants; None when one grant approves every record."""
	doc = settings()
	rows = [r for r in doc.access if r.integration_user == user and r.enabled] if doc.enabled else []
	found = set()
	for row in rows:
		try:
			groups = shared_groups(row, doctype)
		except Refusal:
			continue
		if groups is None:
			return None
		found.update(groups)
	return sorted(found)


def require_shared(row, doctype, names):
	names = sorted({n for n in names if isinstance(n, str) and n})
	outside = [n for n in names if n not in allowed(row, doctype, names)]
	if outside:
		raise Refusal("record_not_shared", 403, doctype=doctype, records=outside[:20])


def visible_rows(row, doctype, rows) -> list:
	"""Rows of a shared master, or of its prices and barcodes, that fall inside the grant's approved scope."""
	if doctype in SHARED:
		ok = allowed(row, doctype, [r["name"] for r in rows])
		return [r for r in rows if r["name"] in ok]
	if doctype in BY_ITEM:
		key = BY_ITEM[doctype]
		ok = allowed(row, "Item", [r.get(key) for r in rows])
		return [r for r in rows if r.get(key) in ok]
	return rows


def desk_permission() -> bool:
	"""The connector's desk tile is for administrators who manage it, never for the integration user."""
	return "System Manager" in frappe.get_roles() and frappe.session.user != "Guest"
