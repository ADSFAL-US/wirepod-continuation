//go:build !linux

package botsetup

func startDiscoveryKeepAlive() error {
	return nil
}

func stopDiscoveryKeepAlive() {}

func cleanupBLEAdapter() {}
