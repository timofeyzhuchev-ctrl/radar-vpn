#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
sdk=${ANDROID_HOME:?}
tools="$sdk/build-tools/35.0.0"
android="$sdk/platforms/android-35/android.jar"
mkdir -p build/{classes,dex}
cd build
curl --retry 3 -fLsS https://github.com/2dust/AndroidLibXrayLite/releases/download/v26.12.22/libv2ray.aar -o core.aar
echo '6dd2e2a0d7a07713790b96109020667594db920153c5a0e924a7dbfa166330e0  core.aar' | sha256sum -c -
unzip -qo core.aar classes.jar 'jni/*/*'
mkdir -p lib
cp -R jni/* lib/
"$tools/aapt2" compile --dir ../android/res -o res.zip
"$tools/aapt2" link -o app.apk -I "$android" --manifest ../android/AndroidManifest.xml res.zip
javac -encoding UTF-8 -source 8 -target 8 -bootclasspath "$android" -cp "classes.jar:$tools/core-lambda-stubs.jar" -d classes ../android/*.java
"$tools/d8" --min-api 24 --lib "$android" --output dex classes.jar classes/net/radarvpn/tv/*.class
zip -qr app.apk lib
zip -qj app.apk dex/classes.dex
"$tools/zipalign" -f 4 app.apk aligned.apk
umask 077
if [[ -n "${STORE_B64:-}" ]]; then
 printf %s "$STORE_B64" | base64 -d > local.p12
else
 export STORE_PASSWORD=$(openssl rand -hex 32)
 keytool -genkeypair -keystore local.p12 -storepass:env STORE_PASSWORD -alias radar -keyalg RSA -keysize 3072 -validity 7300 -dname "CN=Radar VPN Preview"
fi
"$tools/apksigner" sign --ks local.p12 --ks-pass env:STORE_PASSWORD --out RadarVPN.apk aligned.apk
"$tools/apksigner" verify --verbose RadarVPN.apk
