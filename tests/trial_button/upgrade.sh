#!/usr/bin/env bash
# Disposable lab cert. No access to any release credentials.
set -euo pipefail
set +x
umask 077
[[ "$(adb shell getprop ro.kernel.qemu | tr -d '\r')" == 1 ]]
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
tool="$ANDROID_HOME/build-tools/35.0.0/apksigner"
export LAB_PASS=$(openssl rand -hex 32)
keytool -genkeypair -alias lab -keystore "$dir/lab.p12" -storetype PKCS12 \
  -storepass:env LAB_PASS -keyalg RSA -keysize 3072 -validity 2 -dname CN=TestOnly
for src in candidate/RadarVPN.apk build/button/build/RadarVPN.apk; do
  "$tool" sign --ks "$dir/lab.p12" --ks-pass env:LAB_PASS --out "$dir/app.apk" "$src"
  "$tool" verify "$dir/app.apk"
  if [[ "$src" == candidate/* ]]; then
    adb install "$dir/app.apk"
    adb shell am start -W -n net.radarvpn.tv/.Main >/dev/null
    sleep 6
    adb shell am force-stop net.radarvpn.tv
    if adb install -r -t build/button/build/RadarVPN.apk >"$dir/bad" 2>&1; then
      echo "Android accepted an unrelated signer"; exit 1
    fi
    grep -q INSTALL_FAILED_UPDATE_INCOMPATIBLE "$dir/bad"
    adb shell dumpsys package net.radarvpn.tv >"$dir/state"
    grep -q 'versionCode=70226 ' "$dir/state"
    echo wrong_certificate_rejected_previous_package_retained
  else
    adb install -r -t "$dir/app.apk"
    adb shell logcat -c
    adb shell am start -W -n net.radarvpn.tv/.Main --ez verifyUpgrade true >/dev/null
    sleep 6
    adb shell logcat -d -s RadarTest:I >"$dir/result"
    grep -q previous_identity_decrypted "$dir/result"
    echo matching_certificate_upgrade_keystore_preserved
  fi
done
# The following button test must still start with a fresh installation.
adb uninstall net.radarvpn.tv
