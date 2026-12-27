// SPDX-License-Identifier: MPL-2.0
// A single private SOCKS endpoint for an inline OpenVPN profile. No files,
// arguments, system DNS fallback or traffic logs. Closing the parent pipe stops it.
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/netip"
	"os"
	"strings"
	"time"

	"github.com/n0madic/go-openvpn"
	"github.com/n0madic/go-openvpn/pkg/netstack"
	"github.com/n0madic/go-openvpn/pkg/ovpn"
)

type request struct {
	Profile  string
	Address  string
	Password string
}

func noResolver(context.Context, string, string) ([]netip.Addr, error) {
	return nil, errors.New("tunnel DNS unavailable")
}

func main() {
	if err := serve(); err != nil {
		if os.Getenv("RADAR_LAB") == "1" {
			fmt.Fprintln(os.Stderr, "lab:", err)
		}
		os.Exit(1)
	}
}
func serve() error {
	var req request
	rd := bufio.NewReader(io.LimitReader(os.Stdin, 196608))
	raw, err := rd.ReadBytes('\n')
	if err != nil || json.Unmarshal(raw, &req) != nil || len(req.Password) < 24 || len(req.Password) > 100 {
		return errors.New("invalid input")
	}
	addr, err := netip.ParseAddr(req.Address)
	if err != nil || !addr.Is4() {
		return errors.New("invalid address")
	}
	parsed, err := ovpn.Parse(strings.NewReader(req.Profile), &ovpn.ParseOptions{InlineOnly: true, StrictDirectives: true})
	if err != nil || len(parsed.Remotes) != 1 || parsed.AuthUserPass {
		return errors.New("unsupported profile")
	}
	cfg := parsed.Config
	_, port, err := net.SplitHostPort(cfg.RemoteAddr)
	if err != nil {
		return err
	}
	cfg.RemoteAddr = net.JoinHostPort(addr.String(), port)
	cfg.Endpoints = nil
	cfg.HandshakeTimeout = 13 * time.Second
	cfg.AutoReconnect = false
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	cfg.Logger = logger
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() { _, _ = rd.ReadByte(); cancel() }()
	dial, stop := context.WithTimeout(ctx, 16*time.Second)
	defer stop()
	client, err := openvpn.Dial(dial, cfg)
	if err != nil {
		return err
	}
	defer client.Close()
	ns, err := netstack.New(client)
	if err != nil {
		return err
	}
	defer ns.Close()
	r := newResolver(ns, nil, netip.MustParseAddrPort("1.1.1.1:53"), logger)
	r.systemLookupFn = noResolver
	r.startCacheGC(ctx)
	srv, err := newSOCKS5(ns, r, "127.0.0.1:0", "radar:"+req.Password, 5*time.Minute, logger)
	if err != nil {
		return err
	}
	ln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return err
	}
	fmt.Println(ln.Addr().(*net.TCPAddr).Port)
	return srv.Serve(ctx, ln)
}
