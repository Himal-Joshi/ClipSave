package main

import (
	"bufio"
	"context"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"os/signal"
	"strings"
	"syscall"
	"time"
)

const (
	listenAddr     = "0.0.0.0:4750"
	smokescreenURI = "127.0.0.1:4751"
)

func allowedPortForRequest(r *http.Request) (string, bool) {
	if strings.EqualFold(r.Method, http.MethodConnect) {
		target := r.RequestURI
		if target == "" {
			target = r.Host
		}
		_, port, err := net.SplitHostPort(target)
		if err != nil {
			return "", false
		}
		return port, port == "80" || port == "443"
	}

	u := r.URL
	if u == nil || u.Host == "" {
		return "", false
	}
	port := u.Port()
	if port == "" {
		switch strings.ToLower(u.Scheme) {
		case "http":
			port = "80"
		case "https":
			port = "443"
		default:
			return "", false
		}
	}
	// Reject Host header port mismatch smuggling
	if r.Host != "" && strings.Contains(r.Host, ":") {
		if _, hostPort, err := net.SplitHostPort(r.Host); err == nil && hostPort != port {
			return "", false
		}
	}
	return port, port == "80" || port == "443"
}

func handleConnect(w http.ResponseWriter, r *http.Request) {
	upstream, err := net.DialTimeout("tcp", smokescreenURI, 10*time.Second)
	if err != nil {
		http.Error(w, "Egress proxy unavailable", http.StatusBadGateway)
		return
	}
	defer upstream.Close()

	if err := r.Write(upstream); err != nil {
		http.Error(w, "Egress proxy write failure", http.StatusBadGateway)
		return
	}

	br := bufio.NewReader(upstream)
	resp, err := http.ReadResponse(br, r)
	if err != nil {
		http.Error(w, "Egress proxy read failure", http.StatusBadGateway)
		return
	}
	if resp.StatusCode != http.StatusOK {
		for k, vals := range resp.Header {
			for _, v := range vals {
				w.Header().Add(k, v)
			}
		}
		w.WriteHeader(resp.StatusCode)
		_, _ = io.Copy(w, resp.Body)
		_ = resp.Body.Close()
		return
	}
	_ = resp.Body.Close()

	hijacker, ok := w.(http.Hijacker)
	if !ok {
		http.Error(w, "Hijacking not supported", http.StatusInternalServerError)
		return
	}
	clientConn, clientBuf, err := hijacker.Hijack()
	if err != nil {
		http.Error(w, "Hijack failed", http.StatusInternalServerError)
		return
	}
	defer clientConn.Close()

	if _, err := clientConn.Write([]byte("HTTP/1.1 200 Connection Established\r\n\r\n")); err != nil {
		return
	}

	errCh := make(chan error, 2)
	go func() {
		_, cpErr := io.Copy(upstream, clientBuf)
		errCh <- cpErr
	}()
	go func() {
		_, cpErr := io.Copy(clientConn, br)
		errCh <- cpErr
	}()
	<-errCh
}

func main() {
	smokescreenCmd := exec.Command(
		"/usr/local/bin/smokescreen-bin",
		"--listen-ip=127.0.0.1",
		"--listen-port=4751",
	)
	smokescreenCmd.Stdout = os.Stdout
	smokescreenCmd.Stderr = os.Stderr
	if err := smokescreenCmd.Start(); err != nil {
		log.Fatalf("failed to start smokescreen: %v", err)
	}

	// Wait until smokescreen internal socket accepts connections
	for range 30 {
		conn, err := net.DialTimeout("tcp", smokescreenURI, 200*time.Millisecond)
		if err == nil {
			_ = conn.Close()
			break
		}
		time.Sleep(100 * time.Millisecond)
	}

	proxyURL, _ := url.Parse("http://" + smokescreenURI)
	transport := &http.Transport{
		Proxy:               http.ProxyURL(proxyURL),
		DialContext:         (&net.Dialer{Timeout: 15 * time.Second}).DialContext,
		TLSHandshakeTimeout: 10 * time.Second,
	}

	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if _, ok := allowedPortForRequest(r); !ok {
			http.Error(w, "Destination port denied by ClipSave egress policy (only 80/443 allowed)", http.StatusForbidden)
			return
		}
		if strings.EqualFold(r.Method, http.MethodConnect) {
			handleConnect(w, r)
			return
		}

		outReq := r.Clone(r.Context())
		outReq.RequestURI = ""
		resp, err := transport.RoundTrip(outReq)
		if err != nil {
			http.Error(w, "Egress request failed", http.StatusBadGateway)
			return
		}
		defer resp.Body.Close()
		for k, vals := range resp.Header {
			for _, v := range vals {
				w.Header().Add(k, v)
			}
		}
		w.WriteHeader(resp.StatusCode)
		_, _ = io.Copy(w, resp.Body)
	})

	srv := &http.Server{
		Addr:              listenAddr,
		Handler:           handler,
		ReadHeaderTimeout: 10 * time.Second,
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()

	go func() {
		<-ctx.Done()
		_ = srv.Shutdown(context.Background())
		if smokescreenCmd.Process != nil {
			_ = smokescreenCmd.Process.Signal(syscall.SIGTERM)
		}
	}()

	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatalf("egress guard failed: %v", err)
	}
	_ = smokescreenCmd.Wait()
}
