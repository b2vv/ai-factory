package config

import "testing"

// T43 S3: the automatic reclaim threshold is a fraction of the WAL cap; 0 turns it off.
func TestReclaimAtFraction(t *testing.T) {
	if d := Default(); d.ReclaimAtFraction != DefaultReclaimAtFraction || d.Validate() != nil {
		t.Fatal(d.ReclaimAtFraction)
	}
	for _, bad := range []float64{-0.1, 1.1} {
		c := Default()
		c.ReclaimAtFraction = bad
		if c.Validate() == nil {
			t.Fatal("accepted", bad)
		}
	}
	env := map[string]string{"STORAGE_RECLAIM_AT_FRACTION": "0"}
	c, err := Load("", func(k string) string { return env[k] })
	if err != nil || c.ReclaimAtFraction != 0 {
		t.Fatal(c.ReclaimAtFraction, err)
	}
	env["STORAGE_RECLAIM_AT_FRACTION"] = "x"
	if _, err = Load("", func(k string) string { return env[k] }); err == nil {
		t.Fatal("malformed fraction accepted")
	}
}
