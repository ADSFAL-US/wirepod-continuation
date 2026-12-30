package processor

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestDetectEncoding(t *testing.T) {
	if got := detectEncoding([]byte("OggS")); got != "opus" {
		t.Fatalf("detectEncoding(OggS) = %q, want opus", got)
	}
	if got := detectEncoding([]byte{0x00, 0x01}); got != "pcm" {
		t.Fatalf("detectEncoding(pcm) = %q, want pcm", got)
	}
}

func TestBridgeAudioStreamsChunksToSR(t *testing.T) {
	var gotEncoding string
	var gotESN string
	var gotBody string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotEncoding = r.URL.Query().Get("encoding")
		gotESN = r.URL.Query().Get("esn")
		body, err := io.ReadAll(r.Body)
		if err != nil {
			t.Errorf("read request body: %v", err)
		}
		gotBody = string(body)
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"status":"recognized","esn":"0c01","text":"hello"}`))
	}))
	defer server.Close()

	chunks := [][]byte{[]byte("more")}
	recv := func() ([]byte, error) {
		if len(chunks) == 0 {
			return nil, io.EOF
		}
		chunk := chunks[0]
		chunks = chunks[1:]
		return chunk, nil
	}
	proc := &Processor{srURL: server.URL, client: server.Client()}

	text, err := proc.bridgeAudio(
		context.Background(),
		"0c01",
		"session-1",
		[]byte("OggSdata"),
		recv,
	)
	if err != nil {
		t.Fatalf("bridgeAudio() error = %v", err)
	}
	if text != "hello" {
		t.Fatalf("bridgeAudio() text = %q, want hello", text)
	}
	if gotESN != "0c01" {
		t.Fatalf("esn = %q, want 0c01", gotESN)
	}
	if gotEncoding != "opus" {
		t.Fatalf("encoding = %q, want opus", gotEncoding)
	}
	if gotBody != "OggSdatamore" {
		t.Fatalf("body = %q, want OggSdatamore", gotBody)
	}
}

func TestBridgeAudioReportsSRFailure(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.Copy(io.Discard, r.Body)
		w.WriteHeader(http.StatusConflict)
		_, _ = w.Write([]byte(`{"detail":"speech recognition model is not loaded"}`))
	}))
	defer server.Close()
	proc := &Processor{srURL: server.URL, client: server.Client()}

	_, err := proc.bridgeAudio(
		context.Background(),
		"0c01",
		"session-1",
		[]byte{0x00, 0x01},
		func() ([]byte, error) { return nil, io.EOF },
	)
	if err == nil || !strings.Contains(err.Error(), "speech recognition model is not loaded") {
		t.Fatalf("bridgeAudio() error = %v, want model load error", err)
	}
}
