#!/usr/bin/env bash
# Run against the same Java bytecode used by D8. Keep test fixtures outside build/classes.
set -euo pipefail
mkdir -p build/checks
curl -fsSL --max-time 30 --retry 2 https://repo.maven.apache.org/maven2/org/json/json/20240303/json-20240303.jar -o build/checks/json.jar
echo '3cf6cd6892e32e2b4c1c39e0f52f5248a2f5b37646fdfbb79a66b46b618414ed  build/checks/json.jar' | sha256sum -c -
export RADAR_CP="build/checks:build/classes:build/checks/json.jar:build/classes.jar:build/wg.jar:$ANDROID_HOME/platforms/android-35/android.jar"
javac -cp "$RADAR_CP" -d build/checks tests/MultiHopTest.java tests/TunReadinessTest.java tests/NetworkEventsTest.java
timeout 10 java -cp "$RADAR_CP" net.radarvpn.tv.NetworkEventsTest
java -cp "$RADAR_CP" net.radarvpn.tv.TunReadinessTest
java -cp "$RADAR_CP" net.radarvpn.tv.MultiHopTest
curl -fsSL --max-time 90 --retry 2 https://github.com/SagerNet/sing-box/releases/download/v1.14.11/sing-box-1.14.11-linux-amd64.tar.gz -o build/checks/core.tar.gz
echo '4ee312005becc6cdb9315508f42238d2908eac62cde895d2000aa278ec7feeec  build/checks/core.tar.gz' | sha256sum -c -
tar xzf build/checks/core.tar.gz -C build/checks --strip-components=1 sing-box-1.14.11-linux-amd64/sing-box
export SING_BOX=build/checks/sing-box
timeout 150 python -u tests/multihop/loopback.py
