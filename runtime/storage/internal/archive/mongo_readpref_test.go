package archive

import (
	"testing"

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
