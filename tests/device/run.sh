#!/usr/bin/env bash
set -euo pipefail
t="$ANDROID_HOME/build-tools/35.0.0"
a="$ANDROID_HOME/platforms/android-35/android.jar"
mkdir -p build/probe/{classes,dex}
cd build/probe
"$t/aapt2" link -o app.apk -I "$a" --manifest ../../tests/device/AndroidManifest.xml
javac -source 8 -target 8 -bootclasspath "$a" -cp "$t/core-lambda-stubs.jar" -d classes ../../tests/device/Probe.java
"$t/d8" --min-api 24 --lib "$a" --output dex classes/net/radarvpn/probe/*.class
zip -qj app.apk dex/classes.dex
"$t/zipalign" -f 4 app.apk aligned.apk
export TEST_PASS=$(openssl rand -hex 32)
keytool -genkeypair -keystore test.p12 -storepass:env TEST_PASS -alias test -keyalg RSA -dname "CN=Ephemeral test"
"$t/apksigner" sign --ks test.p12 --ks-pass env:TEST_PASS --out probe.apk aligned.apk
adb install probe.apk
python ../../tests/device/run.py
