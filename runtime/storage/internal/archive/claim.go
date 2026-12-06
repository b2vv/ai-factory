package archive

import (
	"context"
	"errors"
	"fmt"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

// claimCollection holds maintenance claims beside the archive collection: a document per operation
// intent key, written before the operation changes anything else in this deployment, so a retry can
// prove it reached the deployment the interrupted attempt wrote (T44 review round 4). It holds no
// archive data and is not billed.
const claimCollection = "storage_maintenance_claims"

func (s *MongoStore) claims() *mongo.Collection {
	return s.coll.Database().Collection(claimCollection)
}

// Claim records key in this deployment. Idempotent; majority-acknowledged like every archive write.
func (s *MongoStore) Claim(key string) error {
	ctx, cancel := context.WithTimeout(context.Background(), s.opTimeout)
	defer cancel()
	_, err := s.claims().UpdateOne(ctx, bson.M{"_id": key}, bson.M{"$setOnInsert": bson.M{"_id": key}}, options.Update().SetUpsert(true))
	return err
}

// Claimed reports whether this deployment carries the claim for key. Read-only, from the primary.
func (s *MongoStore) Claimed(key string) (bool, error) {
	ctx, cancel := context.WithTimeout(context.Background(), s.opTimeout)
	defer cancel()
	err := s.claims().FindOne(ctx, bson.M{"_id": key}).Err()
	if errors.Is(err, mongo.ErrNoDocuments) {
		return false, nil
	}
	return err == nil, err
}

// Unclaim removes the claim for key once its intent is settled; a leftover claim is harmless.
func (s *MongoStore) Unclaim(key string) error {
	ctx, cancel := context.WithTimeout(context.Background(), s.opTimeout)
	defer cancel()
	_, err := s.claims().DeleteOne(ctx, bson.M{"_id": key})
	return err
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
