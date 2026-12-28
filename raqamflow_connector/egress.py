import http.client
import ipaddress
import socket
import ssl
import time
from urllib.parse import urlsplit

import frappe

NOTIFY_PATH = "/api/method/raqamflow.api.erpnext_sync.notify"
DEADLINE_SECONDS = 10
MAX_RESPONSE = 65536
MAX_ADDRESSES = 8


class Blocked(Exception):
	def __init__(self, reason: str):
		super().__init__(reason)
		self.reason = reason


def development() -> bool:
	return bool(frappe.conf.developer_mode) and bool(frappe.conf.allow_tests)


def public(address: str) -> bool:
	ip = ipaddress.ip_address(address)
	if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
		ip = ip.ipv4_mapped
	return ip.is_global and not ip.is_multicast


def check_url(url: str):
	if not isinstance(url, str) or len(url) > 500:
		raise Blocked("invalid_url")
	parts = urlsplit(url)
	if parts.username or parts.password or parts.fragment or parts.query or not parts.hostname:
		raise Blocked("invalid_url")
	if parts.path != NOTIFY_PATH:
		raise Blocked("path_not_allowed")
	if parts.scheme == "https":
		if parts.port not in (None, 443) and not development():
			raise Blocked("port_not_allowed")
		return parts
	if parts.scheme == "http" and development():
		return parts
	raise Blocked("https_required")


def resolve(host: str, port: int) -> str:
	try:
		ipaddress.ip_address(host)
		if not development():
			raise Blocked("literal_address")
	except ValueError:
		pass
	try:
		infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
	except OSError:
		raise Blocked("dns_failed") from None
	addresses = sorted({info[4][0] for info in infos})[:MAX_ADDRESSES]
	if not addresses:
		raise Blocked("dns_failed")
	if not development() and not all(public(a) for a in addresses):
		raise Blocked("address_not_public")
	return addresses[0]


class PinnedHTTPS(http.client.HTTPSConnection):
	def __init__(self, host, address, port, context, timeout):
		super().__init__(host, port, context=context, timeout=timeout)
		self.address = address

	def connect(self):
		sock = socket.create_connection((self.address, self.port), self.timeout)
		self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class PinnedHTTP(http.client.HTTPConnection):
	def __init__(self, host, address, port, timeout):
		super().__init__(host, port, timeout=timeout)
		self.address = address

	def connect(self):
		self.sock = socket.create_connection((self.address, self.port), self.timeout)


def post(url: str, body: bytes, headers: dict) -> int:
	started = time.monotonic()
	parts = check_url(url)
	port = parts.port or (443 if parts.scheme == "https" else 80)
	address = resolve(parts.hostname, port)
	remaining = DEADLINE_SECONDS - (time.monotonic() - started)
	if remaining <= 0:
		raise Blocked("deadline")
	if parts.scheme == "https":
		context = ssl.create_default_context()
		context.check_hostname = True
		context.verify_mode = ssl.CERT_REQUIRED
		conn = PinnedHTTPS(parts.hostname, address, port, context, remaining)
	else:
		conn = PinnedHTTP(parts.hostname, address, port, remaining)
	try:
		conn.request("POST", parts.path, body=body, headers={**headers, "Host": parts.netloc})
		response = conn.getresponse()
		received = 0
		while received <= MAX_RESPONSE:
			left = DEADLINE_SECONDS - (time.monotonic() - started)
			if left <= 0:
				raise Blocked("deadline")
			if conn.sock:
				conn.sock.settimeout(left)
			chunk = response.read(4096)
			if not chunk:
				break
			received += len(chunk)
		if received > MAX_RESPONSE:
			raise Blocked("response_too_large")
		if 300 <= response.status < 400:
			raise Blocked("redirect_refused")
		return response.status
	except ssl.SSLError:
		raise Blocked("tls_failed") from None
	except (OSError, http.client.HTTPException):
		raise Blocked("connection_failed") from None
	finally:
		conn.close()
