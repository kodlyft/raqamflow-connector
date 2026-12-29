import frappe

from raqamflow_connector import __version__

CONTRACT_VERSIONS = ("2",)
SUPPORTED_FRAPPE_MAJOR = 16
SUPPORTED_ERPNEXT_MAJOR = 16
MIN_RAQAMFLOW_CONTRACT = "2"
EVENT_VERSION = 2

READ_CAPABILITIES = {
	"master_read": "allow_master_read",
	"stock_read": "allow_stock_read",
	"account_read": "allow_account_read",
}

WRITE_OPERATIONS = {
	"sales_order.create": {
		"flag": "allow_sales_orders",
		"doctype": "Sales Order",
		"ptypes": ("create", "submit"),
	},
	"delivery_note.create": {
		"flag": "allow_delivery_notes",
		"doctype": "Delivery Note",
		"ptypes": ("create", "submit"),
	},
	"sales_invoice.create": {
		"flag": "allow_sales_invoices",
		"doctype": "Sales Invoice",
		"ptypes": ("create", "submit"),
	},
	"payment_entry.receive": {
		"flag": "allow_payments",
		"doctype": "Payment Entry",
		"ptypes": ("create", "submit"),
	},
	"sales_invoice.return": {
		"flag": "allow_returns",
		"doctype": "Sales Invoice",
		"ptypes": ("create", "submit"),
	},
	"delivery_note.return": {
		"flag": "allow_returns",
		"doctype": "Delivery Note",
		"ptypes": ("create", "submit"),
	},
	"payment_entry.refund": {
		"flag": "allow_returns",
		"doctype": "Payment Entry",
		"ptypes": ("create", "submit"),
	},
	"item_price.set": {"flag": "allow_price_write", "doctype": "Item Price", "ptypes": ("create", "write")},
	"document.cancel": {"flag": "allow_cancellations", "doctype": None, "ptypes": ("cancel",)},
	"purchase_order.create": {
		"flag": "allow_purchasing",
		"doctype": "Purchase Order",
		"ptypes": ("create", "submit"),
	},
	"purchase_receipt.create": {
		"flag": "allow_purchasing",
		"doctype": "Purchase Receipt",
		"ptypes": ("create", "submit"),
	},
	"purchase_invoice.create": {
		"flag": "allow_purchasing",
		"doctype": "Purchase Invoice",
		"ptypes": ("create", "submit"),
	},
	"purchase_receipt.return": {
		"flag": "allow_purchasing",
		"doctype": "Purchase Receipt",
		"ptypes": ("create", "submit"),
	},
	"payment_entry.pay": {
		"flag": "allow_purchasing",
		"doctype": "Payment Entry",
		"ptypes": ("create", "submit"),
	},
	"pos_invoice.create": {"flag": "allow_pos", "doctype": "Sales Invoice", "ptypes": ("create", "submit")},
	"courier_settlement.post": {
		"flag": "allow_payments",
		"doctype": "Journal Entry",
		"ptypes": ("create", "submit"),
	},
}

CANCELLABLE_DOCTYPES = (
	"Sales Order",
	"Delivery Note",
	"Sales Invoice",
	"Payment Entry",
	"Purchase Order",
	"Purchase Receipt",
	"Purchase Invoice",
	"Journal Entry",
)


def major(version: str) -> int:
	try:
		return int(str(version).split(".")[0])
	except ValueError:
		return 0


def platform_versions() -> dict:
	versions = {"frappe": frappe.__version__}
	try:
		import erpnext

		versions["erpnext"] = erpnext.__version__
	except ImportError:
		versions["erpnext"] = None
	return versions


def compatibility() -> dict:
	versions = platform_versions()
	problems = []
	if major(versions["frappe"]) != SUPPORTED_FRAPPE_MAJOR:
		problems.append("frappe_version_untested")
	if not versions["erpnext"]:
		problems.append("erpnext_missing")
	elif major(versions["erpnext"]) != SUPPORTED_ERPNEXT_MAJOR:
		problems.append("erpnext_version_untested")
	return {"compatible": not problems, "problems": problems, **versions}


def describe() -> dict:
	return {
		"connector_version": __version__,
		"contract_versions": list(CONTRACT_VERSIONS),
		"min_raqamflow_contract": MIN_RAQAMFLOW_CONTRACT,
		"event_version": EVENT_VERSION,
		"event_delivery": ["pull", "signed_notify"],
		"supported_frappe_major": SUPPORTED_FRAPPE_MAJOR,
		"supported_erpnext_major": SUPPORTED_ERPNEXT_MAJOR,
	}
