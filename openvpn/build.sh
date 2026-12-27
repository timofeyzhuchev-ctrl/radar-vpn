#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
out="${RADAR_OUTPUT:-$root/build}"
mkdir -p "$out"
out=$(realpath "$out")
cd "$out"
commit=33374140ff87be1ccafb57aae79abe0f783a8ee3
if [[ ! -e ovpn.tgz ]]; then
  curl -fsSL --retry 3 "https://codeload.github.com/n0madic/go-openvpn/tar.gz/$commit" -o ovpn.tgz
fi
echo "c3e18dd54f8aeba30c9f9454c62130ab45409caf9cee3320e609f5b1ba076697  ovpn.tgz" | sha256sum -c -
mkdir -p ovpn-src
tar xzf ovpn.tgz -C ovpn-src --strip-components=1
cd ovpn-src/cmd/openvpn2socks
cp "$root/openvpn/radar.go" .
files=(radar.go connrate.go resolver.go socks5.go socks5_tcp.go socks5_udp.go)
compile() {
  go build -mod=readonly -trimpath -buildvcs=false -ldflags='-s -w' -o "$1" "${files[@]}"
}
if [[ ${1:-linux} == linux ]];then
  cp "$root/openvpn/radar_test.go" .
  CGO_ENABLED=0 go test -mod=readonly "${files[@]}" radar_test.go -v
  CGO_ENABLED=0 compile "$out/radar-openvpn"
  exit
fi
toolchain="${ANDROID_NDK_HOME:?}/toolchains/llvm/prebuilt/linux-x86_64/bin"
for spec in "arm64-v8a arm64 aarch64" "armeabi-v7a arm armv7a" "x86 386 i686" "x86_64 amd64 x86_64";do
  read -r abi arch tool <<<"$spec"
  [[ "$1" == android || "$1" == "$abi" ]] || continue
  mkdir -p "$out/lib/$abi"
  if [[ $arch = arm ]];then compiler=armv7a-linux-androideabi24-clang;else compiler=${tool}-linux-android24-clang;fi
  GOOS=android GOARCH="$arch" CGO_ENABLED=1 CC="$toolchain/$compiler" compile "$out/lib/$abi/libradarovpn.so"
done
