package agent

import (
	"os"
	"path/filepath"
	"testing"
)

func TestWebDomain(t *testing.T) {
	cases := map[string]string{
		`example.net 192.0.2.1 - - [19/Dec/2026:10:00:00 +0100] "GET / HTTP/1.1" 200 512`: "example.net",
		`Status.Example.net:443 192.0.2.1 - - [19/Dec/2026:10:00:00 +0100] "GET /"`:       "status.example.net",
		`default 192.0.2.1 - - [...]`: "default",
		`<script> 192.0.2.1`:          "other",
		``:                            "",
	}
	for line, want := range cases {
		if got := WebDomain(line); got != want {
			t.Errorf("WebDomain(%q) = %q, want %q", line, got, want)
		}
	}
}

func TestCollectWeb(t *testing.T) {
	dir := t.TempDir()
	a := filepath.Join(dir, "access.log")
	b := filepath.Join(dir, "other.log")
	os.WriteFile(a, []byte("example.net 1.2.3.4 - - x\nexample.net 1.2.3.4 - - x\nholly.lan 1.2.3.4 - - y\n"), 0o644)
	os.WriteFile(b, []byte("192.0.2.9 - - [x] \"GET /\"\n192.0.2.9 - - [x] \"GET /a\"\n"), 0o644)
	r := &Report{}
	collectWeb(r, Config{WebLogs: []WebLog{{Path: a}, {Path: b, Domain: "blog.example.net"}, {Path: dir + "/missing.log"}}})
	want := []WebCount{{"blog.example.net", 2}, {"example.net", 2}, {"holly.lan", 1}}
	if len(r.Web) != len(want) {
		t.Fatalf("got %v", r.Web)
	}
	for i := range want {
		if r.Web[i] != want[i] {
			t.Errorf("got %v, want %v", r.Web[i], want[i])
		}
	}
	if len(r.Errors) != 1 {
		t.Errorf("a missing log should be one error, got %v", r.Errors)
	}
}

func TestConfigWeblog(t *testing.T) {
	p := filepath.Join(t.TempDir(), "c.conf")
	os.WriteFile(p, []byte("weblog /var/www/logs/access.log\nweblog /var/www/logs/blog.log Blog.Example.net\n"), 0o644)
	cfg, err := LoadConfig(p)
	if err != nil || len(cfg.WebLogs) != 2 || cfg.WebLogs[1].Domain != "blog.example.net" {
		t.Fatalf("got %+v, %v", cfg.WebLogs, err)
	}
	os.WriteFile(p, []byte("weblog relative.log\n"), 0o644)
	if _, err := LoadConfig(p); err == nil {
		t.Error("a relative path must be refused")
	}
}
