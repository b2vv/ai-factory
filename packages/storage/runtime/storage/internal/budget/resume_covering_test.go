package budget

import (
	"bytes"
	"errors"
	"math"
	"os"
	"path/filepath"
	"reflect"
	"testing"
)

// ResumeCovering admits a matching retry only within its reservation, refreshed cap and free-space floor, leaving the ledger unchanged.
func TestResumeCoveringCapacityBoundaries(t *testing.T) {
	// The ledger itself and an unmeasured component occupy FileBytes + 20.
	// A fresh measurement replaces the old charge of 10 for local.
	const capBytes = FileBytes + 120
	const max = math.MaxInt64
	for _, tc := range []struct {
		name                             string
		cap, headroom, local, free, need int64
		sampleFails                      bool
		allow                            bool
	}{
		{"all limits equal", capBytes, 30, 40, 90, 60, false, true},
		{"smaller retry at both limits", capBytes, 30, 83, 47, 17, false, true},
		{"zero at both limits", capBytes, 30, 100, 30, 0, false, true},
		{"negative need", capBytes, 30, 1, 200, -1, false, false},
		{"retained charge exceeds cap by one with retry", capBytes, 30, 84, 200, 17, false, false},
		{"one below floor after retry", capBytes, 30, 1, 46, 17, false, false},
		{"already over cap", capBytes, 30, 101, 200, 0, false, false},
		{"already below floor", capBytes, 30, 1, 29, 0, false, false},
		{"measurement failed", capBytes, 30, 1, 200, 17, true, false},
		{"exact maximum usage", max, 0, max - FileBytes - 20 - 60, 60, 60, false, true},
		{"usage plus need overflows", max, 0, max - FileBytes - 20 - 59, 60, 60, false, false},
		{"components overflow before retry", max, 0, max - FileBytes - 19, 60, 0, false, false},
		{"high floor short by one", capBytes, max - FileBytes, 1, max - FileBytes + 59, 60, false, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "budget.bin")
			policy := Policy{LiveCap: tc.cap, Headroom: tc.headroom}
			l, err := Initialize(path, policy, func() (Sample, error) {
				return Sample{Components: map[string]int64{"local": 10, "remote": 20}, Free: max}, nil
			})
			if err != nil {
				t.Fatal(err)
			}
			defer l.Close()
			evidence := Evidence{Kind: "restore", KeyHash: "plan", PayloadHash: "payload"}
			if err := l.Reserve(evidence, 60); err != nil {
				t.Fatal(err)
			}
			l.SetSampler(func() (Sample, error) {
				if tc.sampleFails {
					return Sample{}, errors.New("measurement failed")
				}
				return Sample{Components: map[string]int64{"local": tc.local}, Free: tc.free}, nil
			})
			before := l.Snapshot()
			reserved := l.ReservedTotal()
			raw, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			err = l.ResumeCovering(evidence, tc.need)
			if (err == nil) != tc.allow {
				t.Errorf("need %d, local %d, free %d: got %v, want success=%t", tc.need, tc.local, tc.free, err, tc.allow)
			}
			if after := l.Snapshot(); !reflect.DeepEqual(before, after) {
				t.Errorf("state changed from %+v to %+v", before, after)
			}
			if !l.Certain() || l.ReservedTotal() != reserved {
				t.Error("resume changed ledger certainty or reservation counter")
			}
			after, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			if !bytes.Equal(raw, after) {
				t.Error("resume rewrote the ledger")
			}
		})
	}
}
