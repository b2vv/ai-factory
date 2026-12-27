package archive

import (
	"context"
	"errors"
	"net"
	"sync"
	"time"

	"go.mongodb.org/mongo-driver/event"
	"go.mongodb.org/mongo-driver/mongo/options"
)

// ErrReconnected is returned by every dial of a poisoned single-connection client.
var ErrReconnected = errors.New("archive: the maintenance connection was lost or another was opened; refusing a new connection that could reach another server")

// connectionGuard admits exactly one application connection. The driver (v1.17.7,
// x/mongo/driver/topology/pool.go, createConnections) publishes ConnectionCreated in the creating
// goroutine before the new connection dials, so the guard is poisoned before the second application
// connection's dial and the dialer refuses it. Closing the first connection (an error, a pool clear)
// poisons it too. Monitoring connections dial through the same dialer: they work until the guard is
// poisoned and fail afterwards, which only makes every later operation fail sooner.
type connectionGuard struct {
	mu       sync.Mutex
	created  int
	first    uint64
	address  string
	poisoned bool
	dialer   net.Dialer
}

func (g *connectionGuard) event(e *event.PoolEvent) {
	g.mu.Lock()
	defer g.mu.Unlock()
	switch e.Type {
	case event.ConnectionCreated:
		g.created++
		if g.created == 1 {
			g.first, g.address = e.ConnectionID, e.Address
			return
		}
		g.poisoned = true
	case event.ConnectionClosed:
		if g.created > 0 && e.ConnectionID == g.first && e.Address == g.address {
			g.poisoned = true
		}
	case event.PoolCleared:
		if g.created > 0 {
			g.poisoned = true
		}
	}
}

func (g *connectionGuard) isPoisoned() bool {
	g.mu.Lock()
	defer g.mu.Unlock()
	return g.poisoned
}

// DialContext is the client's dialer: it refuses every dial once the guard is poisoned.
func (g *connectionGuard) DialContext(ctx context.Context, network, address string) (net.Conn, error) {
	if g.isPoisoned() {
		return nil, ErrReconnected
	}
	return g.dialer.DialContext(ctx, network, address)
}

// singleConnectionOptions limits opts to one application connection that never expires, guarded by g.
func singleConnectionOptions(opts *options.ClientOptions, g *connectionGuard) *options.ClientOptions {
	g.dialer.KeepAlive = 120 * time.Second
	return opts.SetMaxPoolSize(1).SetMinPoolSize(0).SetMaxConnIdleTime(0).
		SetPoolMonitor(&event.PoolMonitor{Event: g.event}).SetDialer(g)
}
