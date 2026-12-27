// SPDX-License-Identifier: MPL-2.0
package main

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"net"
	"net/netip"
	"sync/atomic"
	"testing"
)

func TestTunnelDNSFailClosed(t *testing.T) {
	old := net.DefaultResolver
	defer func() { net.DefaultResolver = old }()
	var external atomic.Int32
	net.DefaultResolver = &net.Resolver{PreferGo: true, Dial: func(context.Context, string, string) (net.Conn, error) {
		external.Add(1)
		return nil, errors.New("external DNS")
	}}
	r := newResolver(nil, nil, netip.MustParseAddrPort("1.1.1.1:53"), slog.New(slog.NewTextHandler(io.Discard, nil)))
	r.systemLookupFn = noResolver
	healthy := false
	r.queryOverTunnelFn = func(_ context.Context, server netip.AddrPort, host string) ([]netip.Addr, error) {
		if server.String() != "1.1.1.1:53" {
			return nil, errors.New("wrong DNS")
		}
		if !healthy {
			return nil, context.DeadlineExceeded
		}
		return []netip.Addr{netip.MustParseAddr("192.0.2.1")}, nil
	}
	if got, err := r.LookupIP(t.Context(), "radar-test.example"); err == nil || len(got) != 0 || external.Load() != 0 {
		t.Fatal("DNS fallback escaped tunnel")
	}
	healthy = true
	if got, err := r.LookupIP(t.Context(), "radar-test.example"); err != nil || len(got) != 1 || external.Load() != 0 {
		t.Fatal("DNS did not recover")
	}
}
