package archive

import (
	"context"
	"errors"
	"fmt"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
)

// claimCollection holds maintenance claims beside the archive collection: a document {_id: nonce,
// op: key} per attempt of a restore, written before the attempt changes anything else in this
// deployment, so a retry can prove it reached the deployment that attempt wrote. A nonce is never
// reused, so a claim left by an earlier attempt proves nothing for a later one (T44 review round 5,
// R5-3 and R5-4). The logical inventory bills every claim document (logical.ClaimBytes). The archive
// collection can never be this collection (ValidCollectionName).
const claimCollection = "storage_maintenance_claims"

func (s *MongoStore) claims() *mongo.Collection {
	return s.coll.Database().Collection(claimCollection)
}

// Claim records claim nonce of operation op in this deployment. Majority-acknowledged and journaled
// like every archive write: a success was accepted by a primary holding a majority. It is idempotent:
// a retry of the attempt that recorded "claiming:N" finds claim N already there and succeeds (T44
// review round 6, R6-1); a document with this nonce for another operation is refused. It needs no
// privilege beyond find and insert.
func (s *MongoStore) Claim(nonce, op string) error {
	defer noteWrite()
	ctx, cancel := context.WithTimeout(context.Background(), s.opTimeout)
	defer cancel()
	_, err := s.claims().InsertOne(ctx, bson.D{{Key: "_id", Value: nonce}, {Key: "op", Value: op}})
	if !mongo.IsDuplicateKeyError(err) {
		return err
	}
	held, err := s.Claimed(nonce, op)
	if err != nil {
		return err
	}
	if !held {
		return fmt.Errorf("archive: claim %s is held by another operation", nonce)
	}
	return nil
}

// Claimed reports whether this deployment carries claim nonce of operation op. Read-only, from the
// primary.
func (s *MongoStore) Claimed(nonce, op string) (bool, error) {
	ctx, cancel := context.WithTimeout(context.Background(), s.opTimeout)
	defer cancel()
	err := s.claims().FindOne(ctx, bson.D{{Key: "_id", Value: nonce}, {Key: "op", Value: op}}).Err()
	if errors.Is(err, mongo.ErrNoDocuments) {
		return false, nil
	}
	return err == nil, err
}

// DeleteClaim removes claim nonce of operation op, the claim of the attempt that settles the intent,
// and no other: a claim of another nonce may be the live proof of another state's pending attempt on
// the same operation key (T44 review round 6, R6-2). The caller treats a failure as harmless: a
// leftover claim is billed and its nonce is never reused.
func (s *MongoStore) DeleteClaim(nonce, op string) error {
	defer noteWrite()
	ctx, cancel := context.WithTimeout(context.Background(), s.opTimeout)
	defer cancel()
	if _, err := s.claims().DeleteOne(ctx, bson.D{{Key: "_id", Value: nonce}, {Key: "op", Value: op}}); err != nil {
		return err
	}
	// A retry credits the claims it removes, so their absence is read back, not assumed (T44 review
	// round 7).
	left, err := s.claims().CountDocuments(ctx, bson.D{{Key: "_id", Value: nonce}})
	if err != nil {
		return err
	}
	if left != 0 {
		return ErrClaimNotRemoved
	}
	return nil
}

// ErrClaimNotRemoved reports a claim that is still present after its deletion.
var ErrClaimNotRemoved = errors.New("archive: maintenance claim still present after deletion")

// claimCount is the number of claim documents in this deployment, for the logical inventory.
func (s *MongoStore) claimCount(ctx context.Context) (int64, error) {
	return s.claims().CountDocuments(ctx, bson.D{})
}

// claimActions are the actions a restore needs on the claim collection: write, read and remove claims.
var claimActions = []string{"find", "insert", "remove"}

// privilege is one entry of connectionStatus authenticatedUserPrivileges.
type privilege struct {
	Resource struct {
		DB          *string `bson:"db"`
		Collection  *string `bson:"collection"`
		AnyResource bool    `bson:"anyResource"`
	} `bson:"resource"`
	Actions []string `bson:"actions"`
}

// CheckClaimAccess refuses, before a restore reserves anything, a user that could not write, read or
// remove claims in this database's claim collection (T44 review round 5, R5-8). With access control
// off (no authenticated user) nothing is refused here.
func (s *MongoStore) CheckClaimAccess(ctx context.Context) error {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	var status struct {
		AuthInfo struct {
			Users      []bson.Raw  `bson:"authenticatedUsers"`
			Privileges []privilege `bson:"authenticatedUserPrivileges"`
		} `bson:"authInfo"`
	}
	cmd := bson.D{{Key: "connectionStatus", Value: 1}, {Key: "showPrivileges", Value: true}}
	if err := s.coll.Database().RunCommand(ctx, cmd).Decode(&status); err != nil {
		return err
	}
	if len(status.AuthInfo.Users) == 0 {
		return nil
	}
	return claimPrivileges(status.AuthInfo.Privileges, s.coll.Database().Name())
}

// claimPrivileges reports which claim actions privs lack on db's claim collection. A resource matches
// when it is anyResource, or its database is db or "" (every database) and its collection is the
// claim collection or "" (every non-system collection).
func claimPrivileges(privs []privilege, db string) error {
	granted := map[string]bool{}
	for _, p := range privs {
		r := p.Resource
		match := r.AnyResource || (r.DB != nil && r.Collection != nil &&
			(*r.DB == "" || *r.DB == db) && (*r.Collection == "" || *r.Collection == claimCollection))
		if !match {
			continue
		}
		for _, a := range p.Actions {
			granted[a] = true
		}
	}
	var missing []string
	for _, a := range claimActions {
		if !granted[a] {
			missing = append(missing, a)
		}
	}
	if len(missing) > 0 {
		return fmt.Errorf("archive: the Mongo user lacks %v on %s.%s, needed for maintenance claims", missing, db, claimCollection)
	}
	return nil
}

// RequireWritablePrimary refuses a connection whose server is not a writable primary (or a mongos).
// A direct connection to a secondary would otherwise answer emptiness and capacity from lagging data
// (T44 review round 4).
func (s *MongoStore) RequireWritablePrimary(ctx context.Context) error {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	var hello struct {
		IsWritablePrimary bool   `bson:"isWritablePrimary"`
		Msg               string `bson:"msg"`
	}
	if err := s.client.Database("admin").RunCommand(ctx, bson.D{{Key: "hello", Value: 1}}).Decode(&hello); err != nil {
		return err
	}
	if !hello.IsWritablePrimary && hello.Msg != "isdbgrid" {
		return fmt.Errorf("archive: the Mongo server is not a writable primary; connect to the replica set or its primary")
	}
	return nil
}
