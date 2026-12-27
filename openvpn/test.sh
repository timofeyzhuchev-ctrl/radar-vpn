#!/bin/bash
# Use only a disposable CI runner and its private loopback link.
set -euo pipefail
root=$(pwd)
cd build/ovpn-src/test/integration
mkdir -m 700 -p pki
cd pki
umask 077
openssl req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.crt -days 1 -subj /CN=RadarLab 2>/dev/null
for peer in client server;do
  openssl ecparam -name prime256v1 -genkey -noout -out "$peer.key"
  openssl req -new -key "$peer.key" -out "$peer.csr" -subj "/CN=test-$peer" 2>/dev/null
  printf "keyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=%sAuth\nsubjectAltName=DNS:test-%s\n" "$peer" "$peer" > ext
  openssl x509 -req -in "$peer.csr" -CA ca.crt -CAkey ca.key -CAcreateserial -out "$peer.crt" -days 1 -extfile ext
done
/usr/sbin/openvpn --genkey secret tlscrypt.key
sed "s|/etc/openvpn/pki/|$PWD/|g;s/^proto udp$/proto udp4/" ../server.conf > test.conf
echo 'local 127.0.0.1' >>test.conf
echo 'disable-dco' >>test.conf
sudo /usr/sbin/openvpn --config test.conf --writepid "$PWD/pid" --log "$PWD/daemon.log" --daemon
trap 'sudo kill "$(cat pid)" 2>/dev/null || true' EXIT
for i in {1..20};do if sudo grep -q 'Initialization Sequence Completed' daemon.log;then break;fi;sleep .5;done
sudo grep -q 'Initialization Sequence Completed' daemon.log || { sudo tail -8 daemon.log;exit 1; }
RADAR_LAB=1 python "$root/openvpn/echo.py" "$root/build/radar-openvpn" || { sudo tail -24 daemon.log;exit 1; }
