package archive

import (
	"context"
	"errors"
	"strings"
	"testing"

	"go.mongodb.org/mongo-driver/event"
	"go.mongodb.org/mongo-driver/mongo/readpref"
)

// T44 review round 3: capacity inventory and restore read-back use the same client as the
// emptiness check, so every archive read goes to the primary even when the URI asks for a secondary.
func TestMongoClientReadsFromPrimary(t *testing.T) {
	opts := mongoClientOptions("mongodb://h1,h2/?replicaSet=r&readPreference=secondary")
	if opts.ReadPreference == nil || opts.ReadPreference.Mode() != readpref.PrimaryMode {
		t.Fatal("URI read preference kept", opts.ReadPreference)
	}
}

// T44 review round 5, R5-1: a single-connection client admits its first application connection and
// poisons itself on a second one (the driver publishes ConnectionCreated before that connection
// dials), or when the first closes or the pool is cleared; a poisoned client's dialer refuses every
// dial, so no later operation reaches any server.
func TestSingleConnectionGuardRefusesASecondConnection(t *testing.T) {
	for name, events := range map[string][]event.PoolEvent{
		"second connection": {{Type: event.ConnectionCreated, ConnectionID: 1, Address: "a:1"}, {Type: event.ConnectionCreated, ConnectionID: 2, Address: "a:1"}},
		"other server":      {{Type: event.ConnectionCreated, ConnectionID: 1, Address: "a:1"}, {Type: event.ConnectionCreated, ConnectionID: 1, Address: "b:1"}},
		"first closed":      {{Type: event.ConnectionCreated, ConnectionID: 1, Address: "a:1"}, {Type: event.ConnectionClosed, ConnectionID: 1, Address: "a:1"}},
		"pool cleared":      {{Type: event.ConnectionCreated, ConnectionID: 1, Address: "a:1"}, {Type: event.PoolCleared, Address: "a:1"}},
	} {
		g := &connectionGuard{}
		g.event(&events[0])
		if g.isPoisoned() {
			t.Fatal(name, "the first connection poisoned the client")
		}
		g.event(&events[1])
		if !g.isPoisoned() {
			t.Fatal(name, "not poisoned")
		}
		if _, err := g.DialContext(context.Background(), "tcp", "127.0.0.1:1"); !errors.Is(err, ErrReconnected) {
			t.Fatal(name, "a poisoned client dialed", err)
		}
	}
	opts := singleConnectionOptions(mongoClientOptions("mongodb://h1/"), &connectionGuard{})
	if opts.MaxPoolSize == nil || *opts.MaxPoolSize != 1 || opts.MaxConnIdleTime == nil || *opts.MaxConnIdleTime != 0 || opts.Dialer == nil || opts.PoolMonitor == nil {
		t.Fatal("single-connection options not applied", opts.MaxPoolSize, opts.MaxConnIdleTime)
	}
	if opts.WriteConcern == nil || opts.WriteConcern.W != "majority" || opts.WriteConcern.Journal == nil || !*opts.WriteConcern.Journal {
		t.Fatal("maintenance writes must be majority-acknowledged and journaled", opts.WriteConcern)
	}
}

// T44 review round 5, R5-8: the archive collection is never the claim collection, in every opener.
func TestOpenersRefuseMaintenanceCollection(t *testing.T) {
	for _, open := range []func(context.Context, string, string, string) (*MongoStore, error){OpenMongo, OpenMongoForBudget, OpenMongoSingle} {
		if _, err := open(context.Background(), "mongodb://127.0.0.1:1/", "db", claimCollection); err == nil || !strings.Contains(err.Error(), "reserved") {
			t.Fatal("claim collection accepted as the archive", err)
		}
	}
}

// T44 review round 5, R5-8: the claim privilege matcher honors exact, database-wide, collection-wide,
// cluster-wide and anyResource resources, and collects actions across entries.
func TestClaimPrivilegeMatcher(t *testing.T) {
	str := func(s string) *string { return &s }
	entry := func(db, coll *string, any bool, actions ...string) privilege {
		var p privilege
		p.Resource.DB, p.Resource.Collection, p.Resource.AnyResource, p.Actions = db, coll, any, actions
		return p
	}
	all := []string{"find", "insert", "remove", "update"}
	for name, c := range map[string]struct {
		privs []privilege
		ok    bool
	}{
		"exact":            {[]privilege{entry(str("db"), str(claimCollection), false, all...)}, true},
		"database":         {[]privilege{entry(str("db"), str(""), false, all...)}, true},
		"every database":   {[]privilege{entry(str(""), str(claimCollection), false, all...)}, true},
		"everything":       {[]privilege{entry(str(""), str(""), false, all...)}, true},
		"anyResource":      {[]privilege{entry(nil, nil, true, all...)}, true},
		"split actions":    {[]privilege{entry(str("db"), str(claimCollection), false, "find"), entry(str("db"), str(""), false, "insert", "remove")}, true},
		"archive only":     {[]privilege{entry(str("db"), str("archive"), false, all...)}, false},
		"other database":   {[]privilege{entry(str("other"), str(""), false, all...)}, false},
		"read only":        {[]privilege{entry(str("db"), str(""), false, "find")}, false},
		"no remove":        {[]privilege{entry(str("db"), str(""), false, "find", "insert")}, false},
		"cluster resource": {[]privilege{entry(nil, nil, false, all...)}, false},
		"no privileges":    {nil, false},
	} {
		if err := claimPrivileges(c.privs, "db"); (err == nil) != c.ok {
			t.Fatal(name, err)
		}
	}
}
