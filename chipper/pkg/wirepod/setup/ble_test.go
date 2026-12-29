package botsetup

import (
	"errors"
	"fmt"
	"strings"
	"testing"

	"github.com/godbus/dbus/v5"
)

func TestIsMissingDBusObjectError(t *testing.T) {
	unknownObject := dbus.Error{
		Name: "org.freedesktop.DBus.Error.UnknownObject",
		Body: []interface{}{
			`Method "Get" with signature "ss" on interface "org.freedesktop.DBus.Properties" doesn't exist`,
		},
	}

	tests := []struct {
		name string
		err  error
		want bool
	}{
		{name: "nil", err: nil, want: false},
		{name: "dbus error value", err: unknownObject, want: true},
		{name: "wrapped dbus error", err: fmt.Errorf("connect failed: %w", unknownObject), want: true},
		{
			name: "raw error string",
			err:  errors.New(unknownObject.Error()),
			want: true,
		},
		{
			name: "properties method missing",
			err:  errors.New(`Method "Get" with signature "ss" on interface "org.freedesktop.DBus.Properties" doesn't exist`),
			want: true,
		},
		{name: "other bluez error", err: errors.New("org.bluez.Error.Failed: le-connection-abort-by-local"), want: false},
		{name: "generic missing file", err: errors.New("no such file or directory"), want: false},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			if got := isMissingDBusObjectError(test.err); got != test.want {
				t.Fatalf("isMissingDBusObjectError(%v) = %v, want %v", test.err, got, test.want)
			}
		})
	}
}

func TestConnectWithRescanRetriesAfterMissingObject(t *testing.T) {
	missingErr := errors.New(`org.freedesktop.DBus.Error.UnknownObject: Method "Get" with signature "ss" on interface "org.freedesktop.DBus.Properties" doesn't exist`)

	var calls []string
	connectAttempts := 0
	err := connectWithRescan(
		7,
		func(id int) error {
			if id != 7 {
				t.Fatalf("connect id = %d, want 7", id)
			}
			calls = append(calls, "connect")
			connectAttempts++
			if connectAttempts == 1 {
				return missingErr
			}
			return nil
		},
		func() error {
			calls = append(calls, "scan")
			return nil
		},
	)

	if err != nil {
		t.Fatalf("connectWithRescan returned unexpected error: %v", err)
	}
	wantCalls := []string{"connect", "scan", "connect"}
	if strings.Join(calls, ",") != strings.Join(wantCalls, ",") {
		t.Fatalf("calls = %v, want %v", calls, wantCalls)
	}
}

func TestConnectWithRescanDoesNotRetryOtherErrors(t *testing.T) {
	connectErr := errors.New("connection timed out")
	scanCalled := false

	err := connectWithRescan(
		1,
		func(int) error { return connectErr },
		func() error {
			scanCalled = true
			return nil
		},
	)

	if !errors.Is(err, connectErr) {
		t.Fatalf("error = %v, want %v", err, connectErr)
	}
	if scanCalled {
		t.Fatal("rescan must not be called for a non-missing-object error")
	}
}

func TestConnectWithRescanReportsRescanFailure(t *testing.T) {
	missingErr := errors.New("org.freedesktop.DBus.Error.UnknownObject: device is gone")
	scanErr := errors.New("scan failed")

	connectCalls := 0
	err := connectWithRescan(
		1,
		func(int) error {
			connectCalls++
			return missingErr
		},
		func() error { return scanErr },
	)

	if err == nil {
		t.Fatal("expected an error")
	}
	if !strings.Contains(err.Error(), missingErr.Error()) || !strings.Contains(err.Error(), scanErr.Error()) {
		t.Fatalf("error = %q, want both connect and rescan errors", err.Error())
	}
	if connectCalls != 1 {
		t.Fatalf("connect calls = %d, want 1", connectCalls)
	}
}

func TestInitBLEWithRecoveryRetriesAfterRecovery(t *testing.T) {
	firstErr := errors.New("adapter is not ready")
	attempts := 0
	recoverCalls := 0

	err := initBLEWithRecovery(
		func() error {
			attempts++
			if attempts == 1 {
				return firstErr
			}
			return nil
		},
		func() { recoverCalls++ },
	)

	if err != nil {
		t.Fatalf("initBLEWithRecovery returned unexpected error: %v", err)
	}
	if attempts != 2 {
		t.Fatalf("init attempts = %d, want 2", attempts)
	}
	if recoverCalls != 1 {
		t.Fatalf("recover calls = %d, want 1", recoverCalls)
	}
}

func TestInitBLEWithRecoveryReturnsRetryError(t *testing.T) {
	firstErr := errors.New("first init failed")
	retryErr := errors.New("retry init failed")
	attempts := 0
	recoverCalls := 0

	err := initBLEWithRecovery(
		func() error {
			attempts++
			if attempts == 1 {
				return firstErr
			}
			return retryErr
		},
		func() { recoverCalls++ },
	)

	if !errors.Is(err, retryErr) {
		t.Fatalf("error = %v, want %v", err, retryErr)
	}
	if recoverCalls != 1 {
		t.Fatalf("recover calls = %d, want 1", recoverCalls)
	}
}
