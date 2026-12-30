package tokenserver

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/wirepod-continuation/chipper/pkg/vars"
)

func TestUserOwnsBotRequiresKnownRobot(t *testing.T) {
	origPath := vars.BotInfoPath
	t.Cleanup(func() {
		vars.BotInfoPath = origPath
	})
	vars.BotInfoPath = filepath.Join(t.TempDir(), "botSdkInfo.json")
	if err := os.MkdirAll(filepath.Dir(vars.BotInfoPath), 0755); err != nil {
		t.Fatal(err)
	}
	// Reset the in-memory robot list for the test.
	if err := vars.UpdateBotInfo(func(b *vars.RobotInfoStore) {
		b.Robots = []vars.BotInfoRobot{{Esn: "00402650", Activated: true}}
	}); err != nil {
		t.Fatal(err)
	}

	if !userOwnsBot("vic:00402650", "user") {
		t.Fatal("known bot should be owned")
	}
	if userOwnsBot("vic:00402651", "user") {
		t.Fatal("unknown bot should not be owned")
	}
}
