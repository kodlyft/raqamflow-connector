import frappe

from raqamflow_connector import access

ALLOWED_LOGS = ("Activity Log", "Access Log", "Error Log", "Route History", "Version")


def integration_user(user: str) -> bool:
	if user in ("Guest", "Administrator"):
		return False
	doc = access.settings()
	return any(row.integration_user == user for row in doc.access)


def outside_operation() -> bool:
	return not frappe.flags.raqamflow_operation_id and not frappe.flags.raqamflow_connector_internal


def refuse_direct_write(doc, method=None, *args, **kwargs):
	if doc.doctype in ALLOWED_LOGS or frappe.flags.in_install or frappe.flags.in_migrate:
		return
	if not outside_operation() or not integration_user(frappe.session.user):
		return
	frappe.throw(
		frappe._("The RaqamFlow integration user can change records only through the RaqamFlow Connector."),
		frappe.PermissionError,
	)


CONNECTOR_PREFIX = "/api/method/raqamflow_connector.api.v1."
READ_METHODS = {
	"frappe.auth.get_logged_user",
	"frappe.core.doctype.user.user.get_current_user_roles",
	"frappe.utils.change_log.get_versions",
	"frappe.client.get_doc_permissions",
	"frappe.client.has_permission",
	"frappe.core.doctype.user_permission.user_permission.get_current_user_permissions",
	"frappe.client.get_list",
	"frappe.client.get_count",
	"frappe.client.get",
	"frappe.client.get_value",
	"frappe.integrations.oauth2.openid_profile",
	"frappe.integrations.oauth2.revoke_token",
}


def allowed_request(path: str, method: str) -> bool:
	if path.startswith(CONNECTOR_PREFIX):
		return True
	if path.startswith(("/api/resource/", "/api/v1/resource/", "/api/v2/document/")):
		return method in ("GET", "HEAD")
	for prefix in ("/api/method/", "/api/v1/method/", "/api/v2/method/"):
		if path.startswith(prefix):
			return path[len(prefix) :].strip("/") in READ_METHODS
	return False


def request_boundary():
	"""The integration user may call the connector and a fixed set of read-only endpoints, nothing else."""
	request = getattr(frappe.local, "request", None)
	if request is None or not frappe.session or not integration_user(frappe.session.user):
		return
	if allowed_request(request.path or "", (request.method or "").upper()):
		return
	frappe.throw(
		frappe._("The RaqamFlow integration user can only use the RaqamFlow Connector."),
		frappe.PermissionError,
	)
