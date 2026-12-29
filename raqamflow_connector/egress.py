import http.client
import ipaddress
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

import dns.exception
import dns.resolver
import frappe

NOTIFY_PATH = "/api/method/raqamflow.api.erpnext_sync.notify"
DEADLINE_SECONDS = 10
DNS_SECONDS = 3
MAX_RESPONSE = 65536
MAX_ADDRESSES = 8
CHUNK = 4096


class Blocked(Exception):
	def __init__(self, reason: str):
		super().__init__(reason)
		self.reason = reason


class Deadline:
	"""One wall-clock budget on the monotonic clock; every network step gets only what is left."""

	def __init__(self, seconds: float):
		self.end = time.monotonic() + seconds

	def remaining(self) -> float:
		return self.end - time.monotonic()

	def cap(self, seconds: float | None = None) -> float:
		left = self.remaining()
		if left <= 0:
			raise Blocked("deadline")
		return min(seconds, left) if seconds else left


def development() -> bool:
	return bool(frappe.conf.developer_mode) and bool(frappe.conf.allow_tests)


def public(address: str) -> bool:
	try:
		ip = ipaddress.ip_address(address.split("%", 1)[0])
	except ValueError:
		return False
	if isinstance(ip, ipaddress.IPv6Address):
		if "%" in address or ip.scope_id:
			return False
		inner = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
		if inner is None and ip in ipaddress.ip_network("64:ff9b::/96"):
			inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
		if inner is not None and not public(str(inner)):
			return False
	return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_link_local or ip.is_loopback)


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


def lookup(host: str, deadline: Deadline) -> list[str]:
	"""A and AAAA answers inside the DNS share of the deadline; the system resolver has no timeout of its own."""
	resolver = dns.resolver.Resolver()
	found = []
	for rdtype in ("A", "AAAA"):
		try:
			answer = resolver.resolve(host, rdtype, lifetime=deadline.cap(DNS_SECONDS), search=False)
		except dns.resolver.NXDOMAIN:
			raise Blocked("dns_failed") from None
		except dns.resolver.NoAnswer, dns.resolver.NoNameservers:
			continue
		except dns.exception.Timeout:
			raise Blocked("dns_timeout") from None
		except dns.exception.DNSException:
			raise Blocked("dns_failed") from None
		found.extend(record.address for record in answer)
	return list(dict.fromkeys(found))


def resolve(host: str, deadline: Deadline) -> str:
	"""Every answer must be public; the first is pinned, so a rebind cannot move the connection elsewhere."""
	try:
		ipaddress.ip_address(host)
		if not development():
			raise Blocked("literal_address")
		return host
	except ValueError:
		pass
	addresses = lookup(host, deadline)
	if not addresses:
		raise Blocked("dns_failed")
	if len(addresses) > MAX_ADDRESSES:
		raise Blocked("too_many_addresses")
	if not development() and not all(public(a) for a in addresses):
		raise Blocked("address_not_public")
	return addresses[0]


class Pinned(http.client.HTTPConnection):
	"""A connection to an already checked address; abort() unblocks any pending connect, handshake or read."""

	def __init__(self, host, address, port, timeout, context=None):
		super().__init__(host, port, timeout=timeout)
		self.address = address
		self.context = context
		self.raw = None
		self.tls = None
		self.aborted = False

	def connect(self):
		self.raw = socket.create_connection((self.address, self.port), self.timeout)
		if self.aborted:
			raise TimeoutError
		if not self.context:
			self.sock = self.raw
			return
		self.sock = self.tls = self.context.wrap_socket(
			self.raw, server_hostname=self.host, do_handshake_on_connect=False
		)
		if self.aborted:
			raise TimeoutError
		self.sock.do_handshake()

	def abort(self):
		self.aborted = True
		for sock in (self.tls, self.raw):
			if sock is None:
				continue
			try:
				socket.socket.shutdown(sock, socket.SHUT_RDWR)
			except OSError:
				pass


def post(url: str, body: bytes, headers: dict) -> int:
	"""One bounded POST: DNS, connect, TLS, headers and body all inside a single deadline, no redirects."""
	deadline = Deadline(DEADLINE_SECONDS)
	parts = check_url(url)
	port = parts.port or (443 if parts.scheme == "https" else 80)
	address = resolve(parts.hostname, deadline)
	context = None
	if parts.scheme == "https":
		context = ssl.create_default_context()
		context.minimum_version = ssl.TLSVersion.TLSv1_2
		context.check_hostname = True
		context.verify_mode = ssl.CERT_REQUIRED
	conn = Pinned(parts.hostname, address, port, deadline.cap(), context)
	watchdog = threading.Timer(max(deadline.remaining(), 0), conn.abort)
	watchdog.daemon = True
	watchdog.start()
	try:
		conn.request(
			"POST",
			parts.path,
			body=body,
			headers={**headers, "Host": parts.netloc, "Connection": "close", "Accept-Encoding": "identity"},
		)
		(conn.tls or conn.raw).settimeout(deadline.cap())
		response = conn.getresponse()
		if 300 <= response.status < 400:
			raise Blocked("redirect_refused")
		length = (response.getheader("Content-Length") or "").strip()
		if length and (not length.isdigit() or int(length) > MAX_RESPONSE):
			raise Blocked("response_too_large")
		received = 0
		while True:
			(conn.tls or conn.raw).settimeout(deadline.cap())
			chunk = response.read1(CHUNK)
			if not chunk:
				break
			received += len(chunk)
			if received > MAX_RESPONSE:
				raise Blocked("response_too_large")
		if conn.aborted:
			raise Blocked("deadline")
		return response.status
	except Blocked:
		raise
	except ssl.SSLError:
		raise Blocked("deadline" if conn.aborted else "tls_failed") from None
	except TimeoutError:
		raise Blocked("deadline") from None
	except OSError, http.client.HTTPException:
		raise Blocked(
			"deadline" if conn.aborted or deadline.remaining() <= 0 else "connection_failed"
		) from None
	finally:
		watchdog.cancel()
		conn.close()
		for sock in (conn.tls, conn.raw):
			if sock is not None:
				sock.close()
