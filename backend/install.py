import hashlib, urllib.request, io, zipfile, pathlib

data = urllib.request.urlopen(
    "https://github.com/XTLS/Xray-core/releases/download/v26.12.22/Xray-linux-64.zip",
    timeout=100,
).read()
if (
    hashlib.sha256(data).hexdigest()
    != "70d9c5eaee8950b117c1a00ee118ae1e65d3bfd4217c7447a4b37b0cb9d7d34e"
):
    raise ValueError("Xray checksum")
p = pathlib.Path("xray")
p.write_bytes(zipfile.ZipFile(io.BytesIO(data)).read("xray"))
p.chmod(0o755)

bridge = urllib.request.urlopen(
    "https://github.com/timofeyzhuchev-ctrl/radar-vpn/releases/download/v6.1.10/radar-openvpn",
    timeout=100,
).read()
if (
    hashlib.sha256(bridge).hexdigest()
    != "71d97af8c3537e567269f7c9b3dc75e72b22f813186cbed0063407e517e5dc80"
):
    raise ValueError("OpenVPN checksum")
p = pathlib.Path("radar-openvpn")
p.write_bytes(bridge)
p.chmod(0o755)
