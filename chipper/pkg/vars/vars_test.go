package vars

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestEnsureDataDirectoriesCreatesJdocsAndSessionCerts(t *testing.T) {
	root := t.TempDir()
	originalJdocsDir := JdocsDir
	originalSessionCertPath := SessionCertPath
	t.Cleanup(func() {
		JdocsDir = originalJdocsDir
		SessionCertPath = originalSessionCertPath
	})
	JdocsDir = filepath.Join(root, "jdocs")
	SessionCertPath = filepath.Join(root, "session-certs") + string(os.PathSeparator)

	ensureDataDirectories()

	for _, path := range []string{JdocsDir, SessionCertPath} {
		info, err := os.Stat(path)
		if err != nil {
			t.Fatalf("expected directory %s to exist: %v", path, err)
		}
		if !info.IsDir() {
			t.Fatalf("expected %s to be a directory", path)
		}
	}
}

func TestRemoveBotDropsRegistryJdocsAndSessionCert(t *testing.T) {
	root := t.TempDir()
	origJdocsPath, origBotInfoPath, origSessionCertPath := JdocsPath, BotInfoPath, SessionCertPath
	origJdocs, origBotInfo := botJdocs, botInfo
	origRInfo := recurringInfo
	t.Cleanup(func() {
		JdocsPath, BotInfoPath, SessionCertPath = origJdocsPath, origBotInfoPath, origSessionCertPath
		botJdocs, botInfo = origJdocs, origBotInfo
		recurringInfo = origRInfo
	})
	JdocsPath = filepath.Join(root, "jdocs.json")
	BotInfoPath = filepath.Join(root, "botSdkInfo.json")
	SessionCertPath = filepath.Join(root, "session-certs") + string(os.PathSeparator)
	if err := os.MkdirAll(SessionCertPath, 0755); err != nil {
		t.Fatal(err)
	}

	botJdocs = []botjdoc{
		{Thing: "vic:00402650", Name: "vic.AppTokens"},
		{Thing: "vic:00402651", Name: "vic.AppTokens"},
	}
	botInfo = RobotInfoStore{
		GlobalGUID: "global",
		Robots: []BotInfoRobot{
			{Esn: "00402650", IPAddress: "192.168.1.97", GUID: "a", Activated: true},
			{Esn: "00402651", IPAddress: "192.168.1.98", GUID: "b", Activated: true},
		},
	}
	if err := os.WriteFile(filepath.Join(SessionCertPath, "00402650"), []byte("cert"), 0644); err != nil {
		t.Fatal(err)
	}
	AddToRInfo("00402650", "Vector-A", "192.168.1.97")
	MarkBotSeen("00402650")

	if err := RemoveBot("00402650"); err != nil {
		t.Fatalf("RemoveBot returned error: %v", err)
	}

	jdocsBytes, err := os.ReadFile(JdocsPath)
	if err != nil {
		t.Fatal(err)
	}
	var jdocs []botjdoc
	if err := json.Unmarshal(jdocsBytes, &jdocs); err != nil {
		t.Fatal(err)
	}
	if len(jdocs) != 1 || jdocs[0].Thing != "vic:00402651" {
		t.Fatalf("unexpected jdocs after removal: %+v", jdocs)
	}

	robots := GetBotInfo().Robots
	if len(robots) != 1 || robots[0].Esn != "00402651" {
		t.Fatalf("unexpected bots after removal: %+v", robots)
	}
	if _, err := os.Stat(filepath.Join(SessionCertPath, "00402650")); !os.IsNotExist(err) {
		t.Fatalf("session cert should be removed, got err=%v", err)
	}
	if _, ok := FindRecurringInfoByID("Vector-A"); ok {
		t.Fatal("recurring info should be removed")
	}
	if _, ok := BotLastSeen("00402650"); ok {
		t.Fatal("last seen should be cleared")
	}
}

func TestRemoveBotRejectsInvalidEsn(t *testing.T) {
	for _, value := range []string{"", "..", "../x", "a/b"} {
		if err := RemoveBot(value); err == nil || !strings.Contains(err.Error(), "esn") {
			t.Fatalf("RemoveBot(%q) error = %v, want esn error", value, err)
		}
	}
}
