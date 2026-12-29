import json
from urllib.parse import unquote

import frappe

from raqamflow_connector import access

ALLOWED_LOGS = ("Activity Log", "Access Log", "Error Log", "Route History", "Version")
SIGN_IN_RECORDS = ("OAuth Authorization Code", "OAuth Bearer Token")


def integration_user(user: str) -> bool:
	if user in ("Guest", "Administrator"):
		return False
	doc = access.settings()
	return any(row.integration_user == user for row in doc.access)


def outside_operation() -> bool:
	return not frappe.flags.raqamflow_operation_id and not frappe.flags.raqamflow_connector_internal


def refuse_direct_write(doc, method=None, *args, **kwargs):
	if (
		doc.doctype in ALLOWED_LOGS
		or doc.doctype in SIGN_IN_RECORDS
		or frappe.flags.in_install
		or frappe.flags.in_migrate
	):
		return
	if not outside_operation() or not integration_user(frappe.session.user):
		return
	frappe.throw(
		frappe._("The RaqamFlow integration user can change records only through the RaqamFlow Connector."),
		frappe.PermissionError,
	)


CONNECTOR_PREFIX = "/api/method/raqamflow_connector.api.v1."
SIGN_IN_METHODS = {
	"login",
	"logout",
	"frappe.auth.get_logged_user",
	"frappe.core.doctype.user.user.get_current_user_roles",
	"frappe.utils.change_log.get_versions",
	"frappe.core.doctype.user_permission.user_permission.get_current_user_permissions",
	"frappe.integrations.oauth2.authorize",
	"frappe.integrations.oauth2.approve",
	"frappe.integrations.oauth2.openid_profile",
	"frappe.integrations.oauth2.revoke_token",
}
PERMISSION_METHODS = {"frappe.client.get_doc_permissions", "frappe.client.has_permission"}
INSPECTION_DOCTYPES = {"Company"}
PROBE_DOCTYPES = {"Warehouse", "Item", "Price List", "Item Price", "Customer", "Sales Order", "Bin"}
WEB_PAGES = ("/", "/login", "/logout", "/update-password", "/me", "/third_party_apps")
METHOD_PREFIXES = ("/api/method/", "/api/v1/method/", "/api/v2/method/")
RESOURCE_PREFIXES = ("/api/resource/", "/api/v1/resource/", "/api/v2/document/")


def loads(value):
	if isinstance(value, (list, dict)):
		return value
	try:
		return json.loads(value) if value else None
	except ValueError:
		return False


PROBE_KEYS = {
	"fields",
	"limit_page_length",
	"limit",
	"page_length",
	"limit_start",
	"start",
	"order_by",
	"filters",
}


def probe_list(doctype: str, args: dict) -> bool:
	"""A connection check's one-row, name-only list: proves read access without returning records."""
	if doctype in INSPECTION_DOCTYPES:
		return True
	if doctype not in PROBE_DOCTYPES:
		return False
	if set(args) - PROBE_KEYS:
		return False
	fields = loads(args.get("fields"))
	if fields not in (None, ["name"]):
		return False
	if str(args.get("limit_start", args.get("start")) or "0").strip() != "0":
		return False
	if str(args.get("order_by") or "name asc").strip().lower() != "name asc":
		return False
	limit = args.get("limit_page_length", args.get("limit", args.get("page_length")))
	return str(limit or "").strip() in ("1",)


def permission_check(method: str, args: dict) -> bool:
	"""Rights on the company record, or a role-level right with no record named."""
	if method == "frappe.client.has_permission":
		return not args.get("docname")
	return args.get("doctype") in INSPECTION_DOCTYPES


def allowed_request(path: str, method: str, args: dict | None = None) -> bool:
	"""What a connector-bound identity may reach: the connector API, sign-in and connection inspection."""
	args = args or {}
	if path.startswith(CONNECTOR_PREFIX):
		return True
	for prefix in RESOURCE_PREFIXES:
		if path.startswith(prefix):
			if method not in ("GET", "HEAD"):
				return False
			parts = [unquote(p) for p in path[len(prefix) :].strip("/").split("/")]
			if len(parts) == 1:
				return probe_list(parts[0], args)
			return len(parts) == 2 and parts[0] in INSPECTION_DOCTYPES
	for prefix in METHOD_PREFIXES:
		if path.startswith(prefix):
			name = path[len(prefix) :].strip("/")
			if name in SIGN_IN_METHODS:
				return True
			return name in PERMISSION_METHODS and permission_check(name, args)
	if path.startswith("/api/"):
		return False
	return method in ("GET", "HEAD") and (path.rstrip("/") or "/") in WEB_PAGES


def request_boundary():
	"""A connector-bound identity may call the connector and the sign-in and inspection endpoints, nothing else."""
	request = getattr(frappe.local, "request", None)
	if request is None or not frappe.session or not integration_user(frappe.session.user):
		return
	if allowed_request(request.path or "", (request.method or "").upper(), dict(frappe.form_dict or {})):
		return
	frappe.throw(
		frappe._("The RaqamFlow integration user can only use the RaqamFlow Connector."),
		frappe.PermissionError,
	)


def scope_exempt(user: str | None) -> bool:
	user = user or frappe.session.user
	return not outside_operation() or not integration_user(user)


def scope_condition(doctype: str, user: str | None = None) -> str:
	"""permission_query_conditions: an integration user sees shared masters only within its approved scope."""
	if scope_exempt(user):
		return ""
	if doctype == "Item Price":
		return item_price_condition(user)
	groups = access.user_groups(user or frappe.session.user, doctype)
	if groups is None:
		return ""
	if not groups:
		return "1 = 0"
	field = access.SHARED[doctype][0]
	return f"`tab{doctype}`.`{field}` in ({', '.join(frappe.db.escape(g) for g in groups)})"


def item_price_condition(user: str | None) -> str:
	user = user or frappe.session.user
	parts = []
	for doctype, field in (("Item", "item_code"), ("Customer", "customer"), ("Supplier", "supplier")):
		groups = access.user_groups(user, doctype)
		if groups is None:
			continue
		group_field = access.SHARED[doctype][0]
		inside = (
			f"select `name` from `tab{doctype}` where `{group_field}` in "
			f"({', '.join(frappe.db.escape(g) for g in groups)})"
			if groups
			else "select null from dual where 1 = 0"
		)
		clause = f"`tabItem Price`.`{field}` in ({inside})"
		if doctype != "Item":
			clause = f"(ifnull(`tabItem Price`.`{field}`, '') = '' or {clause})"
		parts.append(clause)
	return " and ".join(parts)


def scope_permission(doc, ptype=None, user=None, debug=False):
	"""has_permission: the same scope for a single record, on every native read path."""
	if scope_exempt(user):
		return True
	user = user or frappe.session.user
	doctype = doc.doctype
	if doctype == "Item Price":
		checks = [
			("Item", doc.get("item_code")),
			("Customer", doc.get("customer")),
			("Supplier", doc.get("supplier")),
		]
	else:
		checks = [(doctype, doc.name)]
	for master, name in checks:
		if not name:
			continue
		groups = access.user_groups(user, master)
		if groups is None:
			continue
		group = (
			doc.get(access.SHARED[master][0])
			if master == doctype
			else frappe.db.get_value(master, name, access.SHARED[master][0])
		)
		if group not in groups:
			return False
	return True


def scope_condition_item(user=None, doctype=None):
	return scope_condition("Item", user)


def scope_condition_customer(user=None, doctype=None):
	return scope_condition("Customer", user)


def scope_condition_supplier(user=None, doctype=None):
	return scope_condition("Supplier", user)


def scope_condition_item_price(user=None, doctype=None):
	return scope_condition("Item Price", user)
