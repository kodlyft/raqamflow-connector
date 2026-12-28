"""Validate the built connector wheel and sdist: version, contract, license, required files and no secrets."""

import argparse
import ast
import email.parser
import hashlib
import re
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

PACKAGE = "raqamflow_connector"
STABLE_TAG = re.compile(r"^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
STABLE_VERSION = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
LICENSE_HEADER = "MIT License"

REQUIRED_IN_PACKAGE = (
	"raqamflow_connector/__init__.py",
	"raqamflow_connector/hooks.py",
	"raqamflow_connector/modules.txt",
	"raqamflow_connector/patches.txt",
	"raqamflow_connector/contract.py",
	"raqamflow_connector/api/v1.py",
)
REQUIRED_DOCTYPES = (
	"raqamflow_connector_settings",
	"raqamflow_connector_access",
	"raqamflow_operation",
	"raqamflow_event",
)

FORBIDDEN_NAMES = (
	re.compile(r"(^|/)site_config\.json$"),
	re.compile(r"(^|/)common_site_config\.json$"),
	re.compile(r"(^|/)\.env(\..*)?$"),
	re.compile(r"\.(sql|sql\.gz|sqlite3?|db|dump|bak)$"),
	re.compile(r"\.(pem|key|p12|pfx|crt|cer|jks|keystore)$"),
	re.compile(r"(^|/)id_(rsa|dsa|ecdsa|ed25519)(\.pub)?$"),
	re.compile(r"(^|/)(credentials|secrets?)(\.[a-z]+)?$"),
	re.compile(r"(^|/)(sites|backups|private|logs)/"),
	re.compile(r"(^|/)(\.git|node_modules|__pycache__|\.ruff_cache|\.venv|env)/"),
	re.compile(r"\.py[co]$"),
	re.compile(r"\.log$"),
)

SECRET_PATTERNS = {
	"private key block": re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
	"Shopify access token": re.compile(rb"shp(at|ss|ca|pa)_[0-9a-fA-F]{32}"),
	"GitHub token": re.compile(rb"(ghp|gho|ghs|ghu|ghr|github_pat)_[A-Za-z0-9_]{20,}"),
	"AWS access key ID": re.compile(rb"AKIA[0-9A-Z]{16}"),
	"Slack token": re.compile(rb"xox[abposr]-[A-Za-z0-9-]{10,}"),
	"Frappe db_password entry": re.compile(rb"\"db_password\"\s*:"),
	"Frappe encryption_key entry": re.compile(rb"\"encryption_key\"\s*:"),
}


def fail(errors: list[str], message: str) -> None:
	errors.append(message)


def scan_members(label: str, members: dict[str, bytes], errors: list[str]) -> None:
	for path, data in members.items():
		for pattern in FORBIDDEN_NAMES:
			if pattern.search(path):
				fail(errors, f"{label}: forbidden file {path}")
				break
		for kind, pattern in SECRET_PATTERNS.items():
			if pattern.search(data):
				fail(errors, f"{label}: possible {kind} in {path}")


def wheel_from_sdist(sdist: Path, workdir: Path) -> Path:
	with tarfile.open(sdist, "r:gz") as archive:
		archive.extractall(workdir / "src", filter="data")
	(source,) = (workdir / "src").iterdir()
	subprocess.run(
		[sys.executable, "-m", "build", "--wheel", "--outdir", str(workdir / "dist"), str(source)],
		check=True,
		capture_output=True,
		text=True,
	)
	(wheel,) = (workdir / "dist").glob("*.whl")
	return wheel


def check_rebuilt_wheel(sdist: Path, wheel_files: dict[str, bytes], errors: list[str]) -> None:
	with tempfile.TemporaryDirectory() as workdir:
		try:
			rebuilt = wheel_from_sdist(sdist, Path(workdir))
		except subprocess.CalledProcessError as error:
			fail(errors, f"building a wheel from {sdist.name} failed: {error.stderr[-2000:]}")
			return
		rebuilt_files = read_wheel(rebuilt)
	label = f"wheel built from {sdist.name}"
	package = {p for p in rebuilt_files if not p.split("/", 1)[0].endswith(".dist-info")}
	released = {p for p in wheel_files if not p.split("/", 1)[0].endswith(".dist-info")}
	for path in sorted(released - package):
		fail(errors, f"{label}: missing {path}")
	for path in sorted(package - released):
		fail(errors, f"{label}: has extra {path}")
	for path in sorted(package & released):
		if rebuilt_files[path] != wheel_files[path]:
			fail(errors, f"{label}: {path} differs from the released wheel")
	print(f"{label}: {len(rebuilt_files)} files")


def read_wheel(path: Path) -> dict[str, bytes]:
	with zipfile.ZipFile(path) as archive:
		return {info.filename: archive.read(info) for info in archive.infolist() if not info.is_dir()}


def read_sdist(path: Path) -> dict[str, bytes]:
	members = {}
	with tarfile.open(path, "r:gz") as archive:
		for info in archive.getmembers():
			if info.isfile():
				members[info.name] = archive.extractfile(info).read()
			elif not info.isdir():
				members[info.name] = b""
	return members


def module_version(source: bytes) -> str | None:
	for node in ast.parse(source).body:
		if isinstance(node, ast.Assign) and any(
			isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets
		):
			return ast.literal_eval(node.value)
	return None


def metadata_version(data: bytes) -> str:
	return email.parser.BytesParser().parsebytes(data)["Version"]


def contract_versions(source: bytes) -> list[str] | None:
	for node in ast.parse(source).body:
		if isinstance(node, ast.Assign) and any(
			isinstance(target, ast.Name) and target.id == "CONTRACT_VERSIONS" for target in node.targets
		):
			return list(ast.literal_eval(node.value))
	return None


def check(dist: Path, tag: str | None, rebuild: bool = True) -> list[str]:
	errors: list[str] = []
	wheels = sorted(dist.glob("*.whl"))
	sdists = sorted(dist.glob("*.tar.gz"))
	others = sorted(p.name for p in dist.iterdir() if p not in wheels and p not in sdists)
	if len(wheels) != 1 or len(sdists) != 1:
		fail(errors, f"expected one wheel and one sdist in {dist}, found {len(wheels)} and {len(sdists)}")
		return errors
	if others:
		fail(errors, f"unexpected files in {dist}: {', '.join(others)}")

	wheel, sdist = wheels[0], sdists[0]
	wheel_files = read_wheel(wheel)
	sdist_files = read_sdist(sdist)

	wheel_meta = next((p for p in wheel_files if p.endswith(".dist-info/METADATA")), None)
	wheel_version = metadata_version(wheel_files[wheel_meta]) if wheel_meta else None
	sdist_root = PurePosixPath(next(iter(sdist_files))).parts[0]
	sdist_version = metadata_version(sdist_files.get(f"{sdist_root}/PKG-INFO", b""))
	source_version = module_version(wheel_files.get(f"{PACKAGE}/__init__.py", b""))

	versions = {
		"wheel METADATA": wheel_version,
		"sdist PKG-INFO": sdist_version,
		"__version__": source_version,
	}
	if len(set(versions.values())) != 1 or None in versions.values():
		fail(errors, f"version mismatch: {versions}")
	version = source_version or ""
	if not STABLE_VERSION.match(version):
		fail(errors, f"version {version!r} is not MAJOR.MINOR.PATCH")
	if wheel.name != f"{PACKAGE}-{version}-py3-none-any.whl":
		fail(errors, f"unexpected wheel name {wheel.name}")
	if sdist.name != f"{PACKAGE}-{version}.tar.gz" or sdist_root != f"{PACKAGE}-{version}":
		fail(errors, f"unexpected sdist name {sdist.name}")
	if tag is not None:
		if not STABLE_TAG.match(tag):
			fail(errors, f"tag {tag!r} is not a stable vMAJOR.MINOR.PATCH tag")
		elif tag != f"v{version}":
			fail(errors, f"tag {tag} does not match packaged version {version}")

	contracts = contract_versions(wheel_files.get(f"{PACKAGE}/contract.py", b""))
	if not contracts:
		fail(errors, "contract.py declares no CONTRACT_VERSIONS")
	else:
		print(f"API contract versions: {', '.join(contracts)}")

	wheel_license = [p for p in wheel_files if p.lower().endswith(".dist-info/licenses/license.txt")]
	if not wheel_license or LICENSE_HEADER.encode() not in wheel_files[wheel_license[0]]:
		fail(errors, "wheel is missing the MIT license.txt")
	if LICENSE_HEADER.encode() not in sdist_files.get(f"{sdist_root}/license.txt", b""):
		fail(errors, "sdist is missing the MIT license.txt")

	for required in REQUIRED_IN_PACKAGE:
		if required not in wheel_files:
			fail(errors, f"wheel is missing {required}")
		if f"{sdist_root}/{required}" not in sdist_files:
			fail(errors, f"sdist is missing {required}")
	for doctype in REQUIRED_DOCTYPES:
		path = f"{PACKAGE}/raqamflow_connector/doctype/{doctype}/{doctype}.json"
		if path not in wheel_files:
			fail(errors, f"wheel is missing DocType {doctype}")

	sdist_package = {p.removeprefix(f"{sdist_root}/"): d for p, d in sdist_files.items()}
	scan_members(wheel.name, wheel_files, errors)
	scan_members(sdist.name, sdist_package, errors)

	if rebuild:
		check_rebuilt_wheel(sdist, wheel_files, errors)

	for artifact, files in ((wheel, wheel_files), (sdist, sdist_files)):
		digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
		print(f"{artifact.name}  {artifact.stat().st_size} bytes  {len(files)} files  sha256:{digest}")
	return errors


def main() -> int:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("dist", type=Path)
	parser.add_argument("--tag")
	args = parser.parse_args()
	errors = check(args.dist, args.tag)
	for error in errors:
		print(f"ERROR: {error}", file=sys.stderr)
	if errors:
		return 1
	print("dist check passed")
	return 0


if __name__ == "__main__":
	sys.exit(main())
