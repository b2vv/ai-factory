package maintenance

import "testing"

// T44 review N3: the rollback intent names the whole backup file, every source binding and the
// resolved destination; a change to any of them is another operation.
func TestRollbackKeyBindsTheWholeOperation(t *testing.T) {
	sources := map[string]Source{"a": {Path: "/a.md", Revision: "r1"}}
	key := func(digest string, s map[string]Source, dest string) string {
		k, e := rollbackKey(digest, s, dest)
		if e != nil {
			t.Fatal(e)
		}
		return k
	}
	base := key("d1", sources, `["db","s","u","h",5432]`)
	if base != key("d1", map[string]Source{"a": {Path: "/a.md", Revision: "r1"}}, `["db","s","u","h",5432]`) {
		t.Fatal("key not deterministic")
	}
	for name, k := range map[string]string{
		"backup file": key("d2", sources, `["db","s","u","h",5432]`),
		"source rev":  key("d1", map[string]Source{"a": {Path: "/a.md", Revision: "r2"}}, `["db","s","u","h",5432]`),
		"source path": key("d1", map[string]Source{"a": {Path: "/b.md", Revision: "r1"}}, `["db","s","u","h",5432]`),
		"destination": key("d1", sources, `["db","other","u","h",5432]`),
	} {
		if k == base {
			t.Fatal("rollback key ignores the", name)
		}
	}
}
