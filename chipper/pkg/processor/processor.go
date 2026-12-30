package processor

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"

	pb "github.com/digital-dream-labs/api/go/chipperpb"
	"github.com/wirepod-continuation/chipper/pkg/logger"
	"github.com/wirepod-continuation/chipper/pkg/vtt"
)

const (
	defaultSRURL   = "http://wirepod-sr:8000"
	bridgeTimeout  = 60 * time.Second
	noAudioAction  = "intent_system_noaudio"
	defaultWakeTag = "hey vector"
)

type Processor struct {
	srURL  string
	client *http.Client
}

func New() *Processor {
	srURL := strings.TrimRight(os.Getenv("WIREPOD_SR_URL"), "/")
	if srURL == "" {
		srURL = defaultSRURL
	}
	return &Processor{
		srURL:  srURL,
		client: &http.Client{Timeout: bridgeTimeout},
	}
}

type chunkReader func() ([]byte, error)

type srResponse struct {
	Status string `json:"status"`
	Text   string `json:"text"`
	Detail string `json:"detail"`
}

type srResult struct {
	status string
	text   string
	err    error
}

func detectEncoding(first []byte) string {
	if len(first) > 0 && first[0] == 0x4f {
		return "opus"
	}
	return "pcm"
}

func (p *Processor) bridgeAudio(
	ctx context.Context,
	device string,
	session string,
	first []byte,
	recv chunkReader,
) (string, error) {
	firstChunk := first
	var firstErr error
	for len(firstChunk) == 0 {
		chunk, err := recv()
		if err != nil {
			firstErr = err
			break
		}
		firstChunk = chunk
	}
	if len(firstChunk) == 0 {
		if firstErr != nil && firstErr != io.EOF {
			logger.Println("voice bridge: device=" + device + " no audio: " + firstErr.Error())
		}
		return "", nil
	}
	encoding := detectEncoding(firstChunk)
	logger.Println(
		"voice bridge: device=" + device +
			" session=" + session +
			" encoding=" + encoding +
			" first_bytes=" + fmt.Sprint(len(firstChunk)),
	)

	ctx, cancel := context.WithTimeout(ctx, bridgeTimeout)
	defer cancel()

	pr, pw := io.Pipe()
	resultCh := make(chan srResult, 1)
	values := url.Values{}
	values.Set("esn", device)
	values.Set("encoding", encoding)
	values.Set("wake_phrase", defaultWakeTag)
	endpoint := p.srURL + "/intent_stream?" + values.Encode()

	go func() {
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, pr)
		if err != nil {
			resultCh <- srResult{err: err}
			return
		}
		req.Header.Set("Content-Type", "application/octet-stream")
		resp, err := p.client.Do(req)
		if err != nil {
			resultCh <- srResult{err: err}
			return
		}
		defer resp.Body.Close()
		body, readErr := io.ReadAll(resp.Body)
		if readErr != nil {
			resultCh <- srResult{err: readErr}
			return
		}
		if resp.StatusCode >= 400 {
			detail := strings.TrimSpace(string(body))
			var parsed srResponse
			if json.Unmarshal(body, &parsed) == nil && parsed.Detail != "" {
				detail = parsed.Detail
			}
			resultCh <- srResult{
				err: fmt.Errorf("wirepod-sr returned %d: %s", resp.StatusCode, detail),
			}
			return
		}
		var parsed srResponse
		if err := json.Unmarshal(body, &parsed); err != nil {
			resultCh <- srResult{err: fmt.Errorf("invalid wirepod-sr response: %w", err)}
			return
		}
		resultCh <- srResult{status: parsed.Status, text: parsed.Text}
	}()

	chunkCh := make(chan []byte)
	stopCh := make(chan struct{})
	defer close(stopCh)
	go func() {
		select {
		case chunkCh <- firstChunk:
		case <-stopCh:
			return
		}
		for {
			chunk, err := recv()
			if err != nil {
				close(chunkCh)
				return
			}
			if len(chunk) == 0 {
				continue
			}
			select {
			case chunkCh <- chunk:
			case <-stopCh:
				return
			}
		}
	}()

	for {
		select {
		case res := <-resultCh:
			_ = pw.Close()
			if res.err != nil {
				return "", res.err
			}
			logger.Println(
				"voice bridge: device=" + device +
					" status=" + res.status +
					" text=" + res.text,
			)
			return res.text, nil
		case chunk, ok := <-chunkCh:
			if !ok {
				_ = pw.Close()
				select {
				case res := <-resultCh:
					if res.err != nil {
						return "", res.err
					}
					logger.Println(
						"voice bridge: device=" + device +
							" status=" + res.status +
							" text=" + res.text,
					)
					return res.text, nil
				case <-ctx.Done():
					return "", ctx.Err()
				}
			}
			if _, err := pw.Write(chunk); err != nil {
				_ = pw.CloseWithError(err)
				select {
				case res := <-resultCh:
					if res.err != nil {
						return "", res.err
					}
					logger.Println(
						"voice bridge: device=" + device +
							" status=" + res.status +
							" text=" + res.text,
					)
					return res.text, nil
				case <-ctx.Done():
					return "", ctx.Err()
				}
			}
		case <-ctx.Done():
			_ = pw.CloseWithError(ctx.Err())
			return "", ctx.Err()
		}
	}
}

func (p *Processor) ProcessIntent(req *vtt.IntentRequest) (*vtt.IntentResponse, error) {
	recv := func() ([]byte, error) {
		chunk, err := req.Stream.Recv()
		if err != nil {
			return nil, err
		}
		return chunk.InputAudio, nil
	}
	text, err := p.bridgeAudio(
		context.Background(),
		req.Device,
		req.Session,
		req.FirstReq.InputAudio,
		recv,
	)
	if err != nil {
		logger.Println("voice bridge failed for " + req.Device + ": " + err.Error())
	}
	intent := &pb.IntentResponse{
		Session:  req.Session,
		DeviceId: req.Device,
		IsFinal:  true,
		IntentResult: &pb.IntentResult{
			Action:    noAudioAction,
			QueryText: text,
		},
	}
	if err := req.Stream.Send(intent); err != nil {
		return nil, err
	}
	logger.Println("Bot " + req.Device + " Intent Sent: " + noAudioAction)
	return &vtt.IntentResponse{Intent: intent}, nil
}

func (p *Processor) ProcessKnowledgeGraph(
	req *vtt.KnowledgeGraphRequest,
) (*vtt.KnowledgeGraphResponse, error) {
	recv := func() ([]byte, error) {
		chunk, err := req.Stream.Recv()
		if err != nil {
			return nil, err
		}
		return chunk.InputAudio, nil
	}
	text, err := p.bridgeAudio(
		context.Background(),
		req.Device,
		req.Session,
		req.FirstReq.InputAudio,
		recv,
	)
	if err != nil {
		logger.Println("voice bridge failed for " + req.Device + ": " + err.Error())
	}
	response := &pb.KnowledgeGraphResponse{
		Session:     req.Session,
		DeviceId:    req.Device,
		QueryText:   text,
		CommandType: pb.RobotMode_VOICE_COMMAND.String(),
	}
	if err := req.Stream.Send(response); err != nil {
		return nil, err
	}
	logger.Println("Bot " + req.Device + " Knowledge Graph Sent")
	return &vtt.KnowledgeGraphResponse{Intent: response}, nil
}

func (p *Processor) ProcessIntentGraph(
	req *vtt.IntentGraphRequest,
) (*vtt.IntentGraphResponse, error) {
	recv := func() ([]byte, error) {
		chunk, err := req.Stream.Recv()
		if err != nil {
			return nil, err
		}
		return chunk.InputAudio, nil
	}
	text, err := p.bridgeAudio(
		context.Background(),
		req.Device,
		req.Session,
		req.FirstReq.InputAudio,
		recv,
	)
	if err != nil {
		logger.Println("voice bridge failed for " + req.Device + ": " + err.Error())
	}
	response := &pb.IntentGraphResponse{
		Session:      req.Session,
		DeviceId:     req.Device,
		ResponseType: pb.IntentGraphMode_INTENT,
		IsFinal:      true,
		IntentResult: &pb.IntentResult{
			Action:    noAudioAction,
			QueryText: text,
		},
		CommandType: pb.RobotMode_VOICE_COMMAND.String(),
	}
	if err := req.Stream.Send(response); err != nil {
		return nil, err
	}
	logger.Println("Bot " + req.Device + " Intent Sent: " + noAudioAction)
	return &vtt.IntentGraphResponse{Intent: response}, nil
}
