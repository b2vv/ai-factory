//go:build integration

package archive

import (
	"context"
	"errors"
	"testing"

	"aifactory.local/storage/internal/logical"
	"go.mongodb.org/mongo-driver/bson"
)

// The per-document inventory must equal a full LogicalBytes read after every write
// path this package has, and must refuse a malformed new document like the full read.
func TestInventoryEqualsFullReadThroughEveryWrite(t *testing.T) {
	s := newMongoStore(t)
	ctx := context.Background()
	var inv *Inventory
	check := func(step string) {
		t.Helper()
		full, err := s.LogicalBytes(ctx, 1<<40)
		if err != nil {
			t.Fatal(step, "full", err)
		}
		next, err := s.Inventory(ctx, 1<<40, inv)
		if err != nil || next.Total != full {
			t.Fatalf("%s: incremental %v, full %d (%v)", step, next, full, err)
		}
		inv = next
	}
	check("empty")
	for i, m := range []string{"m1", "m2", "m3"} {
		r := rec("p", "s", m, "text")
		r.Seq = i + 1
		if err := s.Put(r); err != nil {
			t.Fatal(err)
		}
	}
	check("puts")
	r := rec("p", "s", "m2", "text")
	r.Seq = 2
	if err := s.AttachMetadata(Envelope{Version: 2, Record: r, Metadata: Metadata{Generation: "g", Ordinal: 1, Legacy: true}}); err != nil {
		t.Fatal(err)
	}
	check("attach metadata")
	e := Envelope{Version: 2, Record: rec("p", "s2", "m9", "enveloped"), Metadata: Metadata{Generation: "g", Ordinal: 2, Legacy: true}}
	if err := s.PutEnvelope(e); err != nil {
		t.Fatal(err)
	}
	check("put envelope")
	if _, err := s.Purge("p", "s2"); err != nil {
		t.Fatal(err)
	}
	check("purge session")
	// T44 review round 5, R5-10: maintenance claims beside the collection are billed per claim.
	before := inv.Total
	if err := s.Claim("0123456789abcdef0123456789abcdef", "op"); err != nil {
		t.Fatal(err)
	}
	check("claim")
	if inv.Total != before+logical.ClaimBytes {
		t.Fatal("a maintenance claim is not billed", before, inv.Total)
	}
	// T44 review round 6: a retry re-claims its nonce idempotently (R6-1), a nonce held for another
	// operation is refused, and settling one attempt removes its claim only, never another attempt's
	// live proof for the same operation (R6-2).
	if err := s.Claim("0123456789abcdef0123456789abcdef", "op"); err != nil {
		t.Fatal("an idempotent re-claim failed", err)
	}
	if err := s.Claim("0123456789abcdef0123456789abcdef", "other"); err == nil {
		t.Fatal("a nonce held by another operation was claimed")
	}
	if err := s.Claim("fedcba9876543210fedcba9876543210", "op"); err != nil {
		t.Fatal(err)
	}
	check("second claim")
	if inv.Total != before+2*logical.ClaimBytes {
		t.Fatal("re-claims were billed twice or a second claim was not billed", before, inv.Total)
	}
	if err := s.DeleteClaim("fedcba9876543210fedcba9876543210", "op"); err != nil {
		t.Fatal(err)
	}
	if held, err := s.Claimed("0123456789abcdef0123456789abcdef", "op"); err != nil || !held {
		t.Fatal("settling one attempt removed another attempt's claim", held, err)
	}
	if err := s.DeleteClaim("0123456789abcdef0123456789abcdef", "op"); err != nil {
		t.Fatal(err)
	}
	check("claims removed")
	if inv.Total != before {
		t.Fatal("a removed claim is still billed", before, inv.Total)
	}
	bad := toDoc(rec("p", "s3", "m1", "x"))
	raw, _ := bson.Marshal(bad)
	var extra bson.D
	_ = bson.Unmarshal(raw, &extra)
	extra = append(extra, bson.E{Key: "unmanaged", Value: 1})
	if _, err := s.coll.InsertOne(ctx, extra); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Inventory(ctx, 1<<40, inv); err == nil {
		t.Fatal("incremental pass billed an unknown document representation")
	}
	if _, err := s.coll.DeleteOne(ctx, bson.D{{Key: "unmanaged", Value: 1}}); err != nil {
		t.Fatal(err)
	}
	check("after removing the unknown document")
	// Known limit: a body change outside this package is seen only by the full read.
	if _, err := s.coll.UpdateOne(ctx, bson.D{{Key: "message_id", Value: "m1"}}, bson.D{{Key: "$set", Value: bson.D{{Key: "text", Value: "changed outside the store, much longer"}}}}); err != nil {
		t.Fatal(err)
	}
	full, _ := s.LogicalBytes(ctx, 1<<40)
	stale, err := s.Inventory(ctx, 1<<40, inv)
	if err != nil || stale.Total == full {
		t.Fatalf("documented limit changed: incremental %v full %d (%v)", stale, full, err)
	}
	rebuilt, err := s.Inventory(ctx, 1<<40, nil)
	if err != nil || rebuilt.Total != full {
		t.Fatalf("full rebuild must see an out-of-band change: %v %d (%v)", rebuilt, full, err)
	}
	if _, err := s.Inventory(ctx, rebuilt.Total-1, rebuilt); err == nil {
		t.Fatal("incremental pass escaped the cap")
	}
}

// T44 review round 7, R7-1: DeleteClaim reads the claim back. Here the server acknowledges a deletion
// that removes nothing, because the nonce is held by another operation. A retry credits the claims it
// removes, so that is reported, the claim stays, and an absent claim is not an error.
func TestMongoDeleteClaimReadsBack(t *testing.T) {
	s := newMongoStore(t)
	const nonce = "0123456789abcdef0123456789abcdef"
	if err := s.Claim(nonce, "op"); err != nil {
		t.Fatal(err)
	}
	if err := s.DeleteClaim(nonce, "other-op"); !errors.Is(err, ErrClaimNotRemoved) {
		t.Fatal("a claim the deletion did not remove was reported removed", err)
	}
	if held, err := s.Claimed(nonce, "op"); err != nil || !held {
		t.Fatal("the deletion removed another operation's claim", held, err)
	}
	// The second pass deletes a claim that is already gone.
	for range 2 {
		if err := s.DeleteClaim(nonce, "op"); err != nil {
			t.Fatal(err)
		}
		if held, err := s.Claimed(nonce, "op"); err != nil || held {
			t.Fatal("the claim is still present after its deletion", held, err)
		}
	}
}
