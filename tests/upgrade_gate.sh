#!/usr/bin/env bash
# Real signed, no-code test APKs. Synthetic adb transcripts. No device or release key.
set -euo pipefail
umask 077
export BUILD_TOOLS=${BUILD_TOOLS:-"${ANDROID_HOME:?}/build-tools/35.0.0"}
platform=${PLATFORM_JAR:-"${ANDROID_HOME:?}/platforms/android-35/android.jar"}
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
export FIXTURE_PASSWORD=$(openssl rand -hex 24)
for signer in original other; do
  keytool -genkeypair -storepass:env FIXTURE_PASSWORD -keystore "$dir/$signer.p12" \
    -storetype PKCS12 -alias fixture -keyalg RSA -validity 1 -dname "CN=Upgrade fixture" >/dev/null
done
fixture() {
  cat > "$dir/AndroidManifest.xml" <<MANIFEST
<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="${4:-net.radarvpn.tv}" android:versionCode="$2" android:versionName="fixture">
<uses-sdk android:minSdkVersion="24" android:targetSdkVersion="35"/>
<application android:hasCode="false" android:testOnly="true" />
</manifest>
MANIFEST
  "$BUILD_TOOLS/aapt2" link -I "$platform" --manifest "$dir/AndroidManifest.xml" -o "$dir/unsigned.apk"
  "$BUILD_TOOLS/apksigner" sign --ks "$dir/$3.p12" --ks-pass env:FIXTURE_PASSWORD \
    --out "$dir/$1.apk" "$dir/unsigned.apk"
}
fixture baseline 5 original
fixture next 6 original
fixture rotated 6 other
fixture different 6 original net.radarvpn.fixture
verify() { bash tools/verify-upgrade.sh "$dir/$1.apk" "$dir/$2.apk" "$dir/adb.log"; }
reject() {
  if verify "$1" "$2" >"$dir/result" 2>&1 || ! grep -Fq "Upgrade blocked - $3" "$dir/result"; then
    echo "Unexpected result for $1 -> $2 ($3)" >&2
    exit 1
  fi
}
printf 'Performing Streamed Install\r\nSuccess\r\n' > "$dir/adb.log"
verify baseline next >/dev/null
reject baseline rotated "signer changed"
reject baseline different "missing RADAR package"
reject baseline baseline "versionCode did not increase"
reject next baseline "versionCode did not increase"
printf 'Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]\nSuccess\n' > "$dir/adb.log"
reject baseline next "in-place installation not confirmed"
printf 'No Success yet\n' > "$dir/adb.log"
reject baseline next "in-place installation not confirmed"
rm "$dir/adb.log"
reject baseline next "missing in-place"
echo '8 APK upgrade checks passed (synthetic adb results)'
