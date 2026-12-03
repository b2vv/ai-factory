package workflow

import "testing"

// T44 review round 2: maintenance refuses a DSN that may connect to another host.
func TestSingleHost(t *testing.T) {
	if e := SingleHost("postgres://u@db:5432/x"); e != nil {
		t.Fatal("single host (with TLS fallbacks) refused", e)
	}
	if e := SingleHost("postgres://u@a:5432,b:5432/x"); e == nil {
		t.Fatal("multi-host DSN accepted")
	}
}
