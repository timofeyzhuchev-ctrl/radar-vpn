#!/usr/bin/env bash
# One disposable test package. Reuse candidate bytecode and native library byte for byte.
set -euo pipefail
src=tests/multihop/android
t="$ANDROID_HOME/build-tools/35.0.0"
a="$ANDROID_HOME/platforms/android-35/android.jar"
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
apk="$PWD/build/RadarVPN.apk"
"$t/apksigner" verify --verbose "$apk"
mkdir -p "$out/harness" "$out/dex"
cd "$out"
unzip -q "$apk" classes.dex lib/x86_64/libgojni.so
cd - >/dev/null
javac -encoding UTF-8 -source 8 -target 8 -bootclasspath "$a" -cp "build/classes.jar:build/wg.jar:$t/core-lambda-stubs.jar" -d "$out/api" android/*.java
javac -encoding UTF-8 -source 8 -target 8 -bootclasspath "$a" -cp "$out/api:build/classes.jar:$t/core-lambda-stubs.jar" -d "$out/harness" tests/MultiHopTest.java "$src/Lab.java"
"$t/d8" --min-api 30 --lib "$a" --classpath "$out/api" --classpath build/classes.jar --output "$out/dex" "$out"/harness/net/radarvpn/tv/*.class
"$t/aapt2" link -o "$out/lab.apk" -I "$a" --manifest "$src/AndroidManifest.xml"
cd "$out"
mv dex/classes.dex classes2.dex
zip -q lab.apk classes.dex classes2.dex lib/x86_64/libgojni.so
"$t/zipalign" -f 4 lab.apk aligned.apk
export TEST_PASS=$(openssl rand -hex 32)
keytool -genkeypair -keystore test.p12 -storepass:env TEST_PASS -alias test -keyalg RSA -validity 1 -dname "CN=Radar Lab"
"$t/apksigner" sign --ks test.p12 --ks-pass env:TEST_PASS --out "$OLDPWD/build/lab.apk" aligned.apk
for file in classes.dex lib/x86_64/libgojni.so; do
  unzip -p "$OLDPWD/build/lab.apk" "$file" | cmp - "$file"
  echo "candidate content confirmed $file"
done
