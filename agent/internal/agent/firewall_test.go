package agent

import "testing"

func TestPfBlocked(t *testing.T) {
	out := `match in all scrub (no-df)
  [ Evaluations: 900       Packets: 900       Bytes: 9000        States: 0     ]
  [ Inserted: uid 0 pid 1 State Creation Rule ]
block return all
  [ Evaluations: 900       Packets: 40        Bytes: 2000        States: 0     ]
  [ Inserted: uid 0 pid 1 State Creation Rule ]
pass out all flags S/SA
  [ Evaluations: 800       Packets: 7000      Bytes: 70000       States: 3     ]
block drop in on ! lo0 proto tcp from 127.0.0.0/8 to any
  [ Evaluations: 100       Packets: 2         Bytes: 80          States: 0     ]
block drop in quick inet from any to 255.255.255.255
  [ Evaluations: 900       Packets: 300       Bytes: 9000        States: 0     ]
block drop in quick from any to (egress:broadcast)
  [ Evaluations: 900       Packets: 200       Bytes: 9000        States: 0     ]
pass in on egress proto tcp from any to any port = 22 flags S/SA
  [ Evaluations: 50        Packets: 500       Bytes: 5000        States: 1     ]
`
	n, ok := PfBlocked(out)
	if !ok || n != 42 {
		t.Fatalf("PfBlocked = %d, %v; want 42, true", n, ok)
	}
	if _, ok := PfBlocked(""); ok {
		t.Fatal("no rules should not be ok")
	}
}
