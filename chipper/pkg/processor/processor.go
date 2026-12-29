package processor

import (
	"github.com/wirepod-continuation/chipper/pkg/vtt"
)

// Processor is a transport-only placeholder. Speech/intent logic lives in Python;
// the gRPC streaming hooks will be wired to it in a later step.
type Processor struct{}

func (p *Processor) ProcessIntent(req *vtt.IntentRequest) (*vtt.IntentResponse, error) {
	return nil, nil
}

func (p *Processor) ProcessKnowledgeGraph(req *vtt.KnowledgeGraphRequest) (*vtt.KnowledgeGraphResponse, error) {
	return nil, nil
}

func (p *Processor) ProcessIntentGraph(req *vtt.IntentGraphRequest) (*vtt.IntentGraphResponse, error) {
	return nil, nil
}
