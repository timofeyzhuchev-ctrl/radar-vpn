#!/usr/bin/env bash
# A separate test-only APK. No release keys, public installation API, or system CA changes.
set -euo pipefail
umask 077
mkdir -p build/button/build
cp -r android tools build/button/
unzip -q candidate/RadarVPN.apk 'lib/*/libradarovpn.so' 'assets/*' -d build/button/build/
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=localhost' \
  -addext 'subjectAltName=DNS:localhost' -keyout build/localhost.key -out build/localhost.pem 2>/dev/null
cd build/button
mkdir -p android/res/raw
cp ../localhost.pem android/res/raw/fixture.pem
cat > android/res/xml/loopback.xml <<'XML'
<network-security-config>
  <domain-config cleartextTrafficPermitted="false">
    <domain>localhost</domain>
    <trust-anchors><certificates src="@raw/fixture"/></trust-anchors>
  </domain-config>
</network-security-config>
XML
python - <<'PY'
from pathlib import Path
def change(path,old,new):
    file = Path("android") / path
    text = file.read_text()
    assert text.count(old) == 1
    file.write_text(text.replace(old,new))
change("AndroidManifest.xml", "<application ", '<application android:testOnly="true" android:networkSecurityConfig="@xml/loopback" ')
for name in ("hub","reserve"):
    change("Net.java",f"https://radar-vpn-{name}.onrender.com","https://localhost:18443")
# Exercise the production worker with a missing country, then a lost API.
# Only this disposable localhost build understands the extra.
change("Main.java", "Profile.identity(p);", '''if (getIntent().getBooleanExtra("verifyUpgrade", false)) {
                  String previous = Vault.open(p, "installation");
                  if (previous == null || !previous.equals(Profile.identity(p)))
                    throw new AssertionError("lost prior identity");
                  android.util.Log.i("RadarTest", "previous_identity_decrypted");
                }
                Profile.identity(p);
                if (getIntent().getBooleanExtra("checkRefusal", false)) {
                  if (!Profile.current(p) || !p.contains("enc.individual"))
                    throw new AssertionError("missing lease");
                  if (!Profile.load(p, false, "ZZ").isEmpty()
                      || p.contains("enc.individual") || !Profile.current(p))
                    throw new AssertionError("refused routes retained");
                  if (!Profile.load(p, false, "").isEmpty())
                    throw new AssertionError("denied routes returned offline");
                  android.util.Log.i("RadarTest", "refused_routes_evicted");
                }''')
change("Tunnel.java", 'state = "VPN активен";', '''state = "VPN активен";
            android.util.Log.i("RadarTest", "fixture_individual=" + x.optBoolean("individual"));''')
PY
GITHUB_RUN_NUMBER=27 RADAR_SIGNING_MODE=preview bash android/build.sh
