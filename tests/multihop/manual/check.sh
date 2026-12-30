#!/usr/bin/env bash
# Run from the repository root after compiling Android and tests/MultiHopTest.java.
set -euo pipefail
: "${RADAR_CP:?Set RADAR_CP to Android classes, MultiHopTest classes, classes.jar and wg.jar}"
folder=$(mktemp -d)
trap 'rm -rf "$folder"' EXIT
runtime="$folder/runtime.jar"
if [[ -n "${ANDROID_ALL:-}" ]]; then
  runtime="$ANDROID_ALL"
else
  curl -fsSL --max-time 120 https://repo.maven.apache.org/maven2/org/robolectric/android-all/14-robolectric-10818077/android-all-14-robolectric-10818077.jar -o "$runtime"
fi
echo "6be2218c6a53fe3c57bc22ebdc723edcb7270a8a6f187545708aa5c0ed813977  $runtime" | sha256sum -c -
# Put the runtime ahead of SDK stubs for android.net.Uri and org.json.
export RADAR_CP="$folder:$runtime:$RADAR_CP"
if [[ -n "${ECJ_JAR:-}" ]]; then
  compiler=(java -jar "$ECJ_JAR" -8 -proc:none -nowarn)
else
  compiler=(javac)
fi
"${compiler[@]}" -cp "$RADAR_CP" -d "$folder" tests/multihop/manual/*.java
java -cp "$RADAR_CP" net.radarvpn.tv.ManualUriTest
PYTHONPATH=tests/multihop timeout 80 python -u tests/multihop/manual/transfer.py
