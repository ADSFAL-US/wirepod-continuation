//go:build linux && !android

package botsetup

import (
	"context"
	"errors"
	"strings"
	"sync"
	"time"

	"github.com/godbus/dbus/v5"
	"github.com/kercre123/vector-bluetooth/ble"
	"github.com/wirepod-continuation/chipper/pkg/logger"
)

const (
	bluezService     = "org.bluez"
	bluezAdapterPath = "/org/bluez/hci0"
)

var (
	discoveryMu   sync.Mutex
	discoveryConn *dbus.Conn
)

// client is used in the "other" variant of this function
func checkAdapterReady(client *ble.VectorBLE) error {
	bus, err := dbus.SystemBus()
	if err != nil {
		return err
	}
	v, err := bus.Object(bluezService, bluezAdapterPath).GetProperty("org.bluez.Adapter1.Powered")
	if err != nil {
		return errors.New("couldn't read bluetooth adapter state: " + err.Error())
	}
	if powered, ok := v.Value().(bool); !ok || !powered {
		return errors.New("bluetooth is turned off")
	}
	return nil
}

// startDiscoveryKeepAlive holds a separate BlueZ discovery session so temporary
// device objects are not removed by BlueZ between scan and connect.
func startDiscoveryKeepAlive() error {
	discoveryMu.Lock()
	defer discoveryMu.Unlock()
	if discoveryConn != nil {
		return nil
	}
	conn, err := dbus.SystemBusPrivate()
	if err != nil {
		return errors.New("open private system bus: " + err.Error())
	}
	if err := conn.Auth(nil); err != nil {
		_ = conn.Close()
		return errors.New("authenticate system bus: " + err.Error())
	}
	if err := conn.Hello(); err != nil {
		_ = conn.Close()
		return errors.New("hello system bus: " + err.Error())
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	adapter := conn.Object(bluezService, dbus.ObjectPath(bluezAdapterPath))
	if err := adapter.CallWithContext(ctx, "org.bluez.Adapter1.StartDiscovery", 0).Err; err != nil {
		_ = conn.Close()
		return errors.New("start discovery: " + err.Error())
	}
	discoveryConn = conn
	return nil
}

func stopDiscoveryKeepAlive() {
	discoveryMu.Lock()
	defer discoveryMu.Unlock()
	if discoveryConn == nil {
		return
	}
	conn := discoveryConn
	discoveryConn = nil
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	adapter := conn.Object(bluezService, dbus.ObjectPath(bluezAdapterPath))
	_ = adapter.CallWithContext(ctx, "org.bluez.Adapter1.StopDiscovery", 0).Err
	_ = conn.Close()
}

func setAdapterPowered(adapter dbus.BusObject, powered bool) error {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return adapter.CallWithContext(
		ctx,
		"org.freedesktop.DBus.Properties.Set",
		0,
		"org.bluez.Adapter1",
		"Powered",
		dbus.MakeVariant(powered),
	).Err
}

func powerOnAdapter(adapter dbus.BusObject) error {
	var lastErr error
	for attempt := 0; attempt < 3; attempt++ {
		err := setAdapterPowered(adapter, true)
		if err == nil {
			return nil
		}
		lastErr = err
		time.Sleep(300 * time.Millisecond)
	}
	return lastErr
}

func cleanupBLEAdapter() {
	stopDiscoveryKeepAlive()
	bus, err := dbus.SystemBus()
	if err != nil {
		logger.Println("BLE cleanup: system bus error: " + err.Error())
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	var objects map[dbus.ObjectPath]map[string]map[string]dbus.Variant
	root := bus.Object(bluezService, dbus.ObjectPath("/"))
	if err := root.CallWithContext(
		ctx,
		"org.freedesktop.DBus.ObjectManager.GetManagedObjects",
		0,
	).Store(&objects); err != nil {
		logger.Println("BLE cleanup: list bluez objects: " + err.Error())
	} else {
		prefix := bluezAdapterPath + "/"
		for path, interfaces := range objects {
			if _, ok := interfaces["org.bluez.Device1"]; !ok || !strings.HasPrefix(string(path), prefix) {
				continue
			}
			deviceCtx, deviceCancel := context.WithTimeout(context.Background(), 2*time.Second)
			disconnectErr := bus.Object(bluezService, path).
				CallWithContext(deviceCtx, "org.bluez.Device1.Disconnect", 0).Err
			deviceCancel()
			if disconnectErr != nil && !isMissingDBusObjectError(disconnectErr) {
				logger.Println("BLE cleanup: disconnect " + string(path) + ": " + disconnectErr.Error())
			}
		}
	}

	adapter := bus.Object(bluezService, dbus.ObjectPath(bluezAdapterPath))
	if err := setAdapterPowered(adapter, false); err != nil {
		logger.Println("BLE cleanup: power off adapter: " + err.Error())
	} else {
		time.Sleep(300 * time.Millisecond)
	}
	if err := powerOnAdapter(adapter); err != nil {
		logger.Println("BLE cleanup: power on adapter: " + err.Error())
	} else {
		time.Sleep(300 * time.Millisecond)
	}
}
