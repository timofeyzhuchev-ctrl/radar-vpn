#!/usr/bin/env bash
set -euo pipefail
if [[ ${1:-run} != build ]]; then
  adb install build/RadarCheck.apk
  adb logcat -c
  python tests/device/run.py
  exit
fi
t="$ANDROID_HOME/build-tools/35.0.0"
a="$ANDROID_HOME/platforms/android-35/android.jar"
mkdir -p build/probe/{classes,dex}
cd build/probe
curl -fsSL --retry 3 https://dl.google.com/dl/android/maven2/androidx/webkit/webkit/1.12.1/webkit-1.12.1.aar -o web.aar
echo '18a0a51ad129e0c8563f031d46c8a7e61169f56ae84e562a0d75686941262111  web.aar' | sha256sum -c -
unzip -p web.aar classes.jar >web.jar
"$t/aapt2" link -o app.apk -I "$a" --manifest ../../tests/device/AndroidManifest.xml -A ../../tests/device/assets ../res.zip
javac -encoding UTF-8 -source 8 -target 8 -bootclasspath "$a" -cp "web.jar:$t/core-lambda-stubs.jar" -d classes ../../tests/device/*.java
"$t/d8" --min-api 24 --lib "$a" --output dex web.jar classes/net/radarvpn/probe/*.class
zip -qj app.apk dex/classes.dex
"$t/zipalign" -f 4 app.apk aligned.apk
export TEST_PASS=$(openssl rand -hex 32)
keytool -genkeypair -keystore test.p12 -storepass:env TEST_PASS -alias test -keyalg RSA -validity 3650 -dname "CN=Radar Check"
"$t/apksigner" sign --ks test.p12 --ks-pass env:TEST_PASS --out ../RadarCheck.apk aligned.apk
"$t/apksigner" verify ../RadarCheck.apk
