#!/usr/bin/env bash
set +x
set -euo pipefail
cd "$(dirname "$0")/.."
bash tools/signing-mode.sh
umask 077
sign_dir=$(mktemp -d)
trap 'rm -rf -- "$sign_dir"' EXIT
store="$sign_dir/sign.p12"
if [[ "${RADAR_SIGNING_MODE:-release}" == preview ]]; then
  export STORE_PASSWORD=$(openssl rand -hex 32)
  keytool -genkeypair -keystore "$store" -storetype PKCS12 -storepass:env STORE_PASSWORD \
    -alias radar -keyalg RSA -keysize 3072 -validity 7300 -dname "CN=Radar VPN Preview"
else
  printf %s "$STORE_B64" | base64 -d > "$store"
  unset STORE_B64
fi
sdk=${ANDROID_HOME:?}
tools="$sdk/build-tools/35.0.0"
android="$sdk/platforms/android-35/android.jar"
if [[ -n "${GITHUB_RUN_NUMBER:-}" ]]; then
  sed -i "s/versionCode=\"70000\"/versionCode=\"$((70200+GITHUB_RUN_NUMBER))\"/;s/versionName=\"7.0.0\"/versionName=\"7.2.0-rc.$GITHUB_RUN_NUMBER\"/" android/AndroidManifest.xml
fi
mkdir -p build/{classes,dex}
cd build
curl --retry 3 -fLsS https://github.com/2dust/AndroidLibXrayLite/releases/download/v26.12.22/libv2ray.aar -o core.aar
echo '6dd2e2a0d7a07713790b96109020667594db920153c5a0e924a7dbfa166330e0  core.aar' | sha256sum -c -
unzip -qo core.aar classes.jar 'jni/*/*'
curl -fsSL --retry 3 https://repo.maven.apache.org/maven2/com/wireguard/android/tunnel/1.0.20230706/tunnel-1.0.20230706.aar -o wg.aar
echo 'df8f5358d3a350d707b5614a493fc3e4dbd0e60a8aae9d9a0cd3fe10d94a2f64  wg.aar' | sha256sum -c -
unzip -p wg.aar classes.jar > wg.jar
unzip -qo wg.jar 'com/wireguard/crypto/*.class'
mkdir -p lib
cp -R jni/* lib/
if [[ ! -f lib/x86_64/libradarovpn.so ]];then (cd ..;bash openvpn/build.sh android);fi
for abi in arm64-v8a armeabi-v7a x86 x86_64;do test -s "lib/$abi/libradarovpn.so";done
"$tools/aapt2" compile --dir ../android/res -o res.zip
"$tools/aapt2" link -o app.apk -I "$android" --manifest ../android/AndroidManifest.xml res.zip
javac -encoding UTF-8 -source 8 -target 8 -bootclasspath "$android" -cp "classes.jar:wg.jar:$tools/core-lambda-stubs.jar" -d classes ../android/*.java
"$tools/d8" --min-api 24 --lib "$android" --output dex classes.jar com/wireguard/crypto/*.class classes/net/radarvpn/tv/*.class
if [[ ! -d assets ]];then mkdir assets;cp ovpn-src/LICENSE assets/OpenVPN-MPL-2.0.txt;fi
zip -qr app.apk lib assets
zip -qj app.apk dex/classes.dex
"$tools/zipalign" -f 4 app.apk aligned.apk
# Only expose the final APK after the signature and certificate check.
"$tools/apksigner" sign --ks "$store" --ks-pass env:STORE_PASSWORD --out "$sign_dir/signed.apk" aligned.apk
unset STORE_PASSWORD
APKSIGNER="$tools/apksigner" bash ../tools/verify-android.sh "$sign_dir/signed.apk"
mv "$sign_dir/signed.apk" RadarVPN.apk
mv "$sign_dir/signed.apk.cert.sha256" RadarVPN.apk.cert.sha256
