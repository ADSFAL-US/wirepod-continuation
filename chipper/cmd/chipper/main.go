package main

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	chipperpb "github.com/digital-dream-labs/api/go/chipperpb"
	"github.com/digital-dream-labs/api/go/jdocspb"
	"github.com/digital-dream-labs/api/go/tokenpb"
	"github.com/soheilhy/cmux"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials"
	"google.golang.org/grpc/reflection"

	"github.com/wirepod-continuation/chipper/pkg/logger"
	"github.com/wirepod-continuation/chipper/pkg/processor"
	chipperserver "github.com/wirepod-continuation/chipper/pkg/servers/chipper"
	jdocsserver "github.com/wirepod-continuation/chipper/pkg/servers/jdocs"
	tokenserver "github.com/wirepod-continuation/chipper/pkg/servers/token"
	"github.com/wirepod-continuation/chipper/pkg/vars"
	botsetup "github.com/wirepod-continuation/chipper/pkg/wirepod/setup"
)

type cmuxTLSCreds struct{}

func (cmuxTLSCreds) ClientHandshake(ctx context.Context, authority string, conn net.Conn) (net.Conn, credentials.AuthInfo, error) {
	return nil, nil, errors.New("cmuxTLSCreds is server-only")
}

func (cmuxTLSCreds) ServerHandshake(conn net.Conn) (net.Conn, credentials.AuthInfo, error) {
	inner := conn
	if mc, ok := inner.(*cmux.MuxConn); ok {
		inner = mc.Conn
	}
	tc, ok := inner.(*tls.Conn)
	if !ok {
		return conn, nil, nil
	}
	return conn, credentials.TLSInfo{
		State:          tc.ConnectionState(),
		CommonAuthInfo: credentials.CommonAuthInfo{SecurityLevel: credentials.PrivacyAndIntegrity},
	}, nil
}

func (cmuxTLSCreds) Info() credentials.ProtocolInfo {
	return credentials.ProtocolInfo{SecurityProtocol: "tls"}
}

func (c cmuxTLSCreds) Clone() credentials.TransportCredentials {
	return c
}

func (cmuxTLSCreds) OverrideServerName(string) error {
	return nil
}

func envOr(key, fallback string) string {
	if value := os.Getenv(key); value != "" {
		return value
	}
	return fallback
}

func loadCertificate() (tls.Certificate, error) {
	dir := envOr("CHIPPER_EPOD_DIR", "./epod")
	certPEM, err := os.ReadFile(dir + "/ep.crt")
	if err != nil {
		return tls.Certificate{}, fmt.Errorf("read %s/ep.crt: %w", dir, err)
	}
	keyPEM, err := os.ReadFile(dir + "/ep.key")
	if err != nil {
		return tls.Certificate{}, fmt.Errorf("read %s/ep.key: %w", dir, err)
	}
	return tls.X509KeyPair(certPEM, keyPEM)
}

func newGRPCServer(proc *processor.Processor) *grpc.Server {
	srv := grpc.NewServer(grpc.Creds(cmuxTLSCreds{}))
	reflection.Register(srv)

	chipper, err := chipperserver.New(
		chipperserver.WithIntentProcessor(proc),
		chipperserver.WithKnowledgeGraphProcessor(proc),
		chipperserver.WithIntentGraphProcessor(proc),
	)
	if err != nil {
		logger.Println("failed to create chipper gRPC server: " + err.Error())
		os.Exit(1)
	}

	chipperpb.RegisterChipperGrpcServer(srv, chipper)
	jdocspb.RegisterJdocsServer(srv, &jdocsserver.JdocServer{})
	tokenpb.RegisterTokenServer(srv, tokenserver.NewTokenServer())
	return srv
}

func robotRemoteAddr(r *http.Request) string {
	if realIP := r.Header.Get("X-Real-IP"); realIP != "" {
		return realIP
	}
	return r.RemoteAddr
}

func recordHTTPContact(r *http.Request, source string) {
	vars.RecordRobotContact(source, robotRemoteAddr(r))
}

func serveHTTP(l net.Listener) error {
	mux := http.NewServeMux()
	okHandler := func(w http.ResponseWriter, r *http.Request) {
		recordHTTPContact(r, "https-check")
		w.Header().Set("Content-Type", "text/plain")
		fmt.Fprint(w, "ok")
	}
	mux.HandleFunc("/ok", okHandler)
	mux.HandleFunc("/ok:80", okHandler)
	mux.HandleFunc("/health", okHandler)
	server := &http.Server{
		Handler:           mux,
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       2 * time.Minute,
	}
	return server.Serve(l)
}

func startControlServer() {
	mux := http.NewServeMux()
	mux.HandleFunc("/api-ble/", botsetup.BluetoothSetupAPI)
	mux.HandleFunc("/api-robots/delete", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "must use POST", http.StatusMethodNotAllowed)
			return
		}
		if err := vars.RemoveBot(r.FormValue("esn")); err != nil {
			fmt.Fprint(w, "error: "+err.Error())
			return
		}
		fmt.Fprint(w, "success")
	})
	mux.HandleFunc("/api-ble/network-status", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(vars.GetRobotContact())
	})
	mux.HandleFunc("/health", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, `{"status":"ok","component":"chipper"}`)
	})
	addr := envOr("CHIPPER_CONTROL_ADDR", "127.0.0.1:8080")
	go func() {
		logger.Println("control API listening on " + addr)
		if err := http.ListenAndServe(addr, mux); err != nil {
			logger.Println("control API error: " + err.Error())
		}
	}()

	plain := http.NewServeMux()
	plain.HandleFunc("/ok", func(w http.ResponseWriter, r *http.Request) {
		recordHTTPContact(r, "http-check")
		fmt.Fprint(w, "ok")
	})
	plainAddr := envOr("CHIPPER_HTTP_ADDR", "127.0.0.1:8085")
	plainServer := &http.Server{
		Addr:              plainAddr,
		Handler:           plain,
		ReadHeaderTimeout: 10 * time.Second,
	}
	go func() {
		logger.Println("plain check server listening on " + plainAddr)
		if err := plainServer.ListenAndServe(); err != nil {
			logger.Println("plain check server error: " + err.Error())
		}
	}()
}

func main() {
	port := envOr("CHIPPER_PORT", "8084")
	logger.Init()
	vars.Init()
	vars.UpdateConfig(func(c *vars.APIConfig) {
		c.Server.EPConfig = true
		c.Server.Port = port
	})

	cert, err := loadCertificate()
	if err != nil {
		logger.Println("failed to load chipper certificate: " + err.Error())
		os.Exit(1)
	}

	startControlServer()

	tlsConf := &tls.Config{
		Certificates: []tls.Certificate{cert},
		ClientAuth:   tls.RequestClientCert,
		MinVersion:   tls.VersionTLS12,
	}
	listener, err := tls.Listen("tcp", ":"+port, tlsConf)
	if err != nil {
		logger.Println("failed to start TLS listener on port " + port + ": " + err.Error())
		os.Exit(1)
	}

	mux := cmux.New(listener)
	proc := processor.New()
	grpcServer := newGRPCServer(proc)

	go func() {
		if err := grpcServer.Serve(mux.Match(cmux.HTTP2())); err != nil {
			logger.Println("gRPC server error: " + err.Error())
		}
	}()
	go func() {
		if err := serveHTTP(mux.Match(cmux.HTTP1Fast())); err != nil {
			logger.Println("HTTP server error: " + err.Error())
		}
	}()
	go func() {
		if err := mux.Serve(); err != nil {
			logger.Println("cmux server error: " + err.Error())
		}
	}()

	logger.Println("chipper protocol listener started on port " + port)

	stop := make(chan os.Signal, 1)
	signal.Notify(stop, syscall.SIGINT, syscall.SIGTERM)
	<-stop
	grpcServer.GracefulStop()
	listener.Close()
}
