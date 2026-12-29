package vars

import (
	"os"
	"path/filepath"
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
